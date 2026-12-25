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


try:
    from backend.artifact_store import ArtifactStore
except ModuleNotFoundError:
    from artifact_store import ArtifactStore

from backend.routes.forecast_insights import router as forecast_insights_router

from backend.database import MAX_ROWS, engine, get_db_stats, run_readonly_query



logger = logging.getLogger("senpie")



MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")

CHART_TYPES = ["bar", "line", "area", "pie", "donut", "dumbbell", "heatmap"]

PALETTE = ["#8b5cf6", "#10b981", "#f59e0b", "#06b6d4", "#f43f5e", "#6366f1"]

SCHEMA_CACHE_TTL_SECONDS = 300

SCHEMA_TEXT_MAX_CHARS = 4500



app = FastAPI(title="SenPie Open-Source AI Analytics API", version="3.4.0")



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



# Shared SQLite artifact & forecast telemetry store

artifact_store = ArtifactStore(

    db_path=os.getenv("SENPIE_ARTIFACT_DB_PATH", "backend/data/senpie_artifacts.sqlite3")

)

app.state.artifact_store = artifact_store

app.include_router(forecast_insights_router)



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





class SqlRunRequest(BaseModel):

    sql: str

    title: Optional[str] = "Custom SQL Query"

    chart_type: str = "auto"

    visualization: Optional[str] = None

    db_url: Optional[str] = None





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





class SqlRunResponse(BaseModel):

    sql_executed: str

    elapsed_ms: int

    data_results: List[Dict[str, Any]]

    chart_meta: Optional[Dict[str, Any]] = None

    chart: Optional[Dict[str, Any]] = None

    table: Dict[str, Any]

    display: str





# ---------------------------------------------------------- runtime helpers ----

def resolve_groq_client(api_key_override: Optional[str] = None) -> OpenAI:

    env_key = (os.getenv("GROQ_API_KEY") or "").strip()

    key = (api_key_override or env_key).strip()

    if not key:

        raise RuntimeError(

            "GROQ_API_KEY is missing. Set it in .env or provide it in Data Sources."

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





def _compact_sample_row(row: Dict[str, Any]) -> Dict[str, Any]:

    compact: Dict[str, Any] = {}

    for k, v in row.items():

        if isinstance(v, str) and len(v) > 80:

            compact[k] = v[:77] + "..."

        else:

            compact[k] = v

    return compact





def _introspect_engine(target_engine: Any) -> Dict[str, Any]:

    inspector = inspect(target_engine)

    table_names = inspector.get_table_names()

    lines: List[str] = []

    all_fks: List[str] = []

    table_meta: List[Dict[str, Any]] = []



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

            col_names: List[str] = []



            for c in cols:

                col_name = c["name"]

                col_names.append(col_name)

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

                    if null_pct > 0:

                        detail += f" [null:{null_pct}%]"



                    type_lower = col_type.lower()

                    col_lower = col_name.lower()

                    is_textish = any(

                        t in type_lower for t in ("char", "text", "varchar", "enum", "bool")

                    )

                    skip_distinct = any(

                        col_lower.endswith(s) for s in ("_id", "_uuid", "_code", "_at", "_date")

                    ) or col_lower in ("id", "uuid")

                    if is_textish and not skip_distinct:

                        distinct_rows = conn.execute(

                            text(

                                f'SELECT DISTINCT "{col_name}" FROM "{tbl}" '

                                f'WHERE "{col_name}" IS NOT NULL ORDER BY "{col_name}" LIMIT 10'

                            )

                        ).fetchall()

                        if 0 < len(distinct_rows) <= 8:

                            vals = [str(r[0])[:30] for r in distinct_rows]

                            detail += f" [vals:{json.dumps(vals)}]"



                col_details.append(detail)



            table_meta.append({"name": tbl, "rows": total_rows, "columns": col_names})



            sample_rows = [

                _compact_sample_row(dict(r._mapping))

                for r in conn.execute(text(f'SELECT * FROM "{tbl}" LIMIT 1')).fetchall()

            ]

            block = (

                f"Table: {tbl} (~{total_rows} rows)\n"

                f"Cols: " + "; ".join(col_details)

            )

            if fk_notes:

                block += "\nFKs: " + "; ".join(fk_notes)

            block += f"\nSample: {json.dumps(sample_rows, default=str)}"

            lines.append(block)



    if all_fks:

        lines.append("JOIN PATHS: " + "; ".join(all_fks))



    schema_text = "\n\n".join(lines)

    if len(schema_text) > SCHEMA_TEXT_MAX_CHARS:

        schema_text = (

            schema_text[:SCHEMA_TEXT_MAX_CHARS]

            + "\n... [schema truncated for TPM budget]"

        )



    return {

        "tables": table_names,

        "table_count": len(table_names),

        "table_meta": table_meta,

        "foreign_keys": all_fks,

        "text": schema_text,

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





_FORBIDDEN_SQL = re.compile(

    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|VACUUM|ANALYZE|DO|CALL)\b",

    re.IGNORECASE,

)





def validate_readonly_sql(sql: str) -> str:

    cleaned = (sql or "").strip()

    if not cleaned:

        raise ValueError("SQL query cannot be empty.")

    without_trailing = cleaned[:-1].strip() if cleaned.endswith(";") else cleaned

    if ";" in without_trailing:

        raise ValueError("Multiple SQL statements are not allowed.")

    cleaned = without_trailing

    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):

        raise ValueError("Only read-only SELECT or WITH queries are permitted.")

    if _FORBIDDEN_SQL.search(cleaned):

        raise ValueError("Destructive or DDL SQL keywords are not allowed.")

    return cleaned





def execute_readonly_on_target(

    target_engine: Any, is_custom: bool, sql: str

) -> Tuple[List[str], List[Dict[str, Any]], int]:

    cleaned = validate_readonly_sql(sql)

    if not is_custom:

        return run_readonly_query(cleaned)



    wrapped = f"SELECT * FROM ({cleaned}) AS _senpie_sub LIMIT {MAX_ROWS}"

    start = time.perf_counter()

    with target_engine.connect() as conn:

        conn.execute(text("SET LOCAL statement_timeout = 8000"))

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

DATA_RULES = """- Write ONE read-only PostgreSQL SELECT (CTEs allowed). No semicolons, no DDL/DML.
- Use only schema tables/columns and FOREIGN KEY JOIN PATHS. Include COUNT(*)/COUNT(id) when counts/bookings/reviews are asked.
- Clean text currency/numbers before aggregating: NULLIF(REGEXP_REPLACE(col, '[^0-9.]', '', 'g'), '')::NUMERIC.
- PostgreSQL has NO round(double precision, integer): ALWAYS cast float/percentile/stddev expressions to ::numeric before ROUND(..., 2), e.g. ROUND((PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x))::numeric, 2).
- Cast category/id/date axis columns to text.
- Do not invent filters. Use clear snake_case aliases (no generic value/metric/count1 or all/any filler).
- Prefer human-readable label columns over numeric IDs for chart axes.
- Every non-aggregated column or CTE alias referenced in a SELECT must appear in GROUP BY or be produced by a prior CTE/subquery.
- Never nest window functions (no OVER (...) inside OVER (...), SUM/AVG/LAG/RANK over another window call).
- Compute LAG/LEAD/deltas in a CTE after GROUP BY; put any second-pass rolling/rank window in a separate subsequent CTE.
- Never cast date or 'YYYY-MM' text columns to ::numeric; for numeric time-index math (e.g., slope/trend), use ROW_NUMBER() OVER (ORDER BY month) or EXTRACT(EPOCH FROM date_col)::numeric instead.
- Never fabricate or append forecast/future rows in SQL; return only historical rows from the database. Forecasting is handled by the backend tournament engine."""

ADVANCED_SQL_PATTERNS = """- Use CTEs in strict order: (1) clean/cast -> (2) GROUP BY aggregate -> (3) first window/delta CTE -> (4) optional second window CTE.
- Window ops: AVG(...) OVER (), SUM(...) OVER () w/ NULLIF, RANK()/ROW_NUMBER() OVER (PARTITION BY ... ORDER BY ...), LAG(...), moving avg frame, (PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY ...))::numeric.
- Never mix GROUP BY with ungrouped CTE columns or window functions in the same SELECT; guard division with NULLIF(..., 0)."""





def _format_history_for_prompt(history: List[HistoryTurn]) -> str:

    recent = history[-3:]

    if not recent:

        return ""

    blocks: List[str] = ["RECENT CONTEXT (LAST 3 TURNS):"]

    for idx, turn in enumerate(recent, start=1):

        entry = f"T{idx} Q: {turn.question.strip()[:160]}"

        if turn.sql:

            entry += f"\nT{idx} SQL: {' '.join(turn.sql.split())[:260]}"

        if turn.answer_summary:

            entry += f"\nT{idx} A: {turn.answer_summary.strip()[:120]}"

        blocks.append(entry)

    return "\n".join(blocks)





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

        viz_rule = f'Set chart_type to "{viz_mode}" and shape the query to fit it.'

    else:

        viz_rule = "Choose the best chart_type for the question and data."



    history_block = _format_history_for_prompt(history or [])

    history_section = f"\n\n{history_block}\n" if history_block else "\n"



    system = f"""You are SenPie, a PostgreSQL analytics planner.

Schema:



{schema_text}{history_section}

Rules:

{DATA_RULES}

{ADVANCED_SQL_PATTERNS}

- Use RECENT CONTEXT only when the question implicitly references prior results, entities, filters, grains, or comparisons; otherwise write a standalone query.

- Category comparisons: ORDER BY metric DESC LIMIT 12 (pie/donut: LIMIT 6 or LIMIT 8 AFTER any follow-up exclusions). Time series may return more rows ordered by time.

- bar/line/area: x + 1..4 numeric cols; pie/donut: 1 cat + 1 numeric (ALWAYS apply LIMIT 6 or LIMIT 8 AFTER any follow-up exclusions so the donut renders readably); dumbbell: 1 cat + 2 numeric (LIMIT 10); heatmap: 1 cat + 2+ numeric.

- Use display "table" for record listings/details or >4 numeric cols (LIMIT 100); else "chart".

- {viz_rule}



Return JSON only:

  "needs_query": bool, "direct_answer": string, "sql": string, "chart_type": one of {CHART_TYPES},

  "display": "chart" | "table", "title": string, "description": string,

  "x_key": string, "value_keys": [string], "column_labels": {{alias: short_label_max_20_chars}}."""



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

        "Answer using ONLY the query results. Do not invent numbers or causes. "

        "Report available figures first and note any missing requested metrics. "

        "Never list out more than 5 individual categories in prose—summarize the top highlights, total count, and any excluded items only. "

        "Plain text only (no markdown, tables, asterisks, or headings). "

        + ("Up to 6 sentences with key figures, outliers, and drivers." if deep else "2 to 3 sentences.")

    )

    payload = (

        f"Q: {question}\nSQL: {sql}\n"

        f"Rows (<=25): {json.dumps(rows[:25], default=str)}"

    )

    if extra_evidence:

        payload += f"\nExtra findings: {json.dumps(extra_evidence, default=str)}"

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

            "sample": primary_rows[:10],

        }

    ]



    for idx in range(max_followups):

        system = f"""You are SenPie's Deep Research investigator on a PostgreSQL database.

Schema:



{schema_text}



Rules:

{DATA_RULES}

{ADVANCED_SQL_PATTERNS}

- Run another read-only query only if it adds drivers, outliers, or context (GROUP BY / LIMIT 15).

- Return JSON only: {{"done": bool, "rationale": string, "sql": string}}."""



        user_payload = (

            f"Q: {question}\n"

            f"Findings: {json.dumps(history_summary, default=str)}"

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

                "rows": f_rows[:10],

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





def _build_chart_and_table(

    title: str,

    description: str,

    viz_mode: str,

    plan_like: Dict[str, Any],

    columns: List[str],

    rows: List[Dict[str, Any]],

) -> Tuple[str, Dict[str, Any], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:

    rounded_rows = [_round_row(r) for r in rows]

    x_key = plan_like.get("x_key") if plan_like.get("x_key") in columns else columns[0]

    id_cols = {c for c in columns if _is_id_like(c)}

    if x_key in id_cols:

        name_cols = [

            c for c in columns

            if c != x_key and c not in id_cols and not _is_numeric_col(rounded_rows, c)

        ]

        if name_cols:

            x_key = name_cols[0]

    numeric = [

        c for c in columns

        if c != x_key and c not in id_cols and _is_numeric_col(rounded_rows, c)

    ]

    value_keys = [k for k in (plan_like.get("value_keys") or []) if k in numeric] or numeric



    decision = decide_display(plan_like, rounded_rows, x_key, value_keys, viz_mode)

    raw_labels = plan_like.get("column_labels")

    col_labels: Dict[str, str] = (

        {

            str(k): str(v).strip()[:24]

            for k, v in raw_labels.items()

            if isinstance(v, str) and v.strip()

        }

        if isinstance(raw_labels, dict)

        else {}

    )

    table = build_table(title, columns, rounded_rows, len(rounded_rows) >= MAX_ROWS, col_labels)



    chart: Optional[Dict[str, Any]] = None

    chart_meta: Optional[Dict[str, Any]] = None

    if decision["display"] == "chart":

        keys = decision["value_keys"]

        chart = {

            "id": f"chart-{int(time.time() * 1000)}",

            "title": title,

            "description": description,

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

    return decision["display"], table, chart, chart_meta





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

                "Check sample values (text columns holding currency/numbers, spellings) and relax filters."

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



        title = plan.get("title") or f"Analysis: {req.query}"

        display, table, chart, chart_meta = _build_chart_and_table(

            title=title,

            description=plan.get("description") or req.query,

            viz_mode=viz_mode,

            plan_like=plan,

            columns=columns,

            rows=rows,

        )



        steps.append(

            ResearchStep(

                step="Visualization Planner",

                detail=(

                    f"Chose a {chart['type']} chart"

                    if chart

                    else "Chose a table" if display == "table" else "Answered in text"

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



        return ChatResponse(

            answer=answer,

            sql_executed=sql,

            data_results=rows,

            chart_meta=chart_meta,

            chart=chart,

            table=table,

            display=display,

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





def _is_numeric_col_type(col_type: str) -> bool:

    t = col_type.lower()

    return any(k in t for k in ("int", "numeric", "decimal", "real", "double", "float", "money"))





def _skip_kpi_col(name: str) -> bool:

    n = name.lower()

    return n in {

        "id", "uuid", "pk", "lat", "latitude", "lon", "lng", "longitude", "zip", "postal_code"

    } or n.endswith(("_id", "_uuid", "_code", "_year", "_month", "_day"))





def _fallback_kpis(

    schema: Dict[str, Any],

    target_engine: Any,

    is_custom: bool,

    existing_labels: set,

    existing_values: set,

) -> List[Dict[str, str]]:

    """Fast, schema-agnostic fallback using cached table_meta counts first."""

    table_meta: List[Dict[str, Any]] = schema.get("table_meta") or []

    if not table_meta:

        return []



    ranked = sorted(table_meta, key=lambda t: t.get("rows", 0), reverse=True)

    added: List[Dict[str, str]] = []



    for tbl_info in ranked[:2]:

        if (len(existing_labels) + len(added)) >= 3:

            break

        label = f"total_{tbl_info['name']}"

        formatted = _fmt_kpi(tbl_info.get("rows", 0), "number")

        if label.lower() in existing_labels or formatted in existing_values:

            continue

        added.append({"label": label, "value": formatted})

        existing_labels.add(label.lower())

        existing_values.add(formatted)



    if (len(existing_labels) + len(added)) < 3:

        primary_tbl = ranked[0]["name"]

        inspector = inspect(target_engine)

        for col in inspector.get_columns(primary_tbl):

            if (len(existing_labels) + len(added)) >= 3:

                break

            col_name = col["name"]

            if _skip_kpi_col(col_name) or not _is_numeric_col_type(str(col["type"])):

                continue

            label = f"avg_{col_name}"

            if label.lower() in existing_labels:

                continue

            try:

                sql = (

                    f'SELECT AVG(NULLIF(REGEXP_REPLACE("{col_name}"::text, \'[^0-9.-]\', \'\', \'g\'), \'\')::numeric) '

                    f'FROM "{primary_tbl}"'

                )

                cols, rows, _ = execute_readonly_on_target(target_engine, is_custom, sql)

                if rows and cols and rows[0][cols[0]] is not None:

                    formatted = _fmt_kpi(rows[0][cols[0]], "decimal")

                    if formatted not in existing_values:

                        added.append({"label": label, "value": formatted})

                        existing_labels.add(label.lower())

                        existing_values.add(formatted)

                        break

            except Exception as exc:

                logger.debug("Fallback KPI skipped (%s): %s", label, getattr(exc, "orig", exc))



    return added





def build_kpis(groq_client: OpenAI, target_engine: Any, is_custom: bool) -> List[Dict[str, str]]:

    schema = load_schema_for_target(target_engine, is_custom)

    base_system = f"""Choose exactly 3 distinct headline metrics for a dashboard over this PostgreSQL schema:



{schema['text']}



Rules:

{DATA_RULES}

- Return 3 distinct KPIs with different labels and different underlying queries.

- Each SQL must return 1 row and 1 numeric column.



JSON only: {{"kpis": [{{"label": string, "sql": string, "format": "number" | "currency" | "percent" | "decimal"}}]}}."""



    plan = llm_json(groq_client, base_system, "Choose the 3 headline metrics.")

    kpis_out: List[Dict[str, str]] = []

    seen_labels = set()

    seen_values = set()



    for item in (plan.get("kpis") or [])[:3]:

        label = str(item.get("label") or "").strip()

        sql = str(item.get("sql") or "").strip()

        if not label or not sql or label.lower() in seen_labels:

            continue

        try:

            cols, rows, _ = execute_readonly_on_target(target_engine, is_custom, sql)

            if rows and cols and rows[0][cols[0]] is not None:

                val = _fmt_kpi(rows[0][cols[0]], item.get("format", "number"))

                kpis_out.append({"label": label, "value": val})

                seen_labels.add(label.lower())

                seen_values.add(val)

        except Exception as exc:

            logger.warning("KPI failed (%s): %s", label, str(getattr(exc, "orig", exc)).splitlines()[0])



    if len(kpis_out) < 3:

        kpis_out.extend(_fallback_kpis(schema, target_engine, is_custom, seen_labels, seen_values))



    return kpis_out[:3]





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

        cache_key = f"{'env' if not is_custom else target_engine.url}::{effective_key[-6:]}"

        if cache_key not in _kpi_cache or refresh:

            try:

                built = build_kpis(groq_client, target_engine, is_custom)

                if built:

                    _kpi_cache[cache_key] = built

            except Exception:

                logger.exception("KPI generation failed")

                return {"kpis": _kpi_cache.get(cache_key, [])}

        return {"kpis": _kpi_cache.get(cache_key, [])}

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





@app.post("/api/sql/run", response_model=SqlRunResponse)

def run_sql(req: SqlRunRequest):

    target_engine, is_custom = resolve_db_target(req.db_url)

    try:

        if target_engine is None:

            raise HTTPException(status_code=400, detail="DATABASE_URL is not configured.")

        cleaned_sql = validate_readonly_sql(req.sql)

        columns, rows, elapsed_ms = execute_readonly_on_target(

            target_engine, is_custom, cleaned_sql

        )

        rounded_rows = [_round_row(r) for r in rows]

        viz_mode = req.visualization or req.chart_type or "auto"

        title = req.title or "Custom SQL Query"

        display, table, chart, chart_meta = _build_chart_and_table(

            title=title,

            description="Executed via Live SQL Editor",

            viz_mode=viz_mode,

            plan_like={"display": "table" if viz_mode == "auto" else "chart"},

            columns=columns,

            rows=rounded_rows,

        )

        return SqlRunResponse(

            sql_executed=cleaned_sql,

            elapsed_ms=elapsed_ms,

            data_results=rounded_rows,

            chart_meta=chart_meta,

            chart=chart,

            table=table,

            display=display,

        )

    except ValueError as exc:

        raise HTTPException(status_code=400, detail=str(exc))

    except HTTPException:

        raise

    except Exception as exc:

        logger.exception("sql run failed")

        reason = str(getattr(exc, "orig", exc)).splitlines()[0]

        raise HTTPException(status_code=400, detail=reason)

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

                answer=f"⚠️ Backend setup incomplete: set {', '.join(missing)} in .env or provide them in Data Sources."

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