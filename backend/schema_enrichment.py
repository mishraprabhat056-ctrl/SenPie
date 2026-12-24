from __future__ import annotations

from typing import Any
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine


def build_enriched_schema(
    engine: Engine,
    schema: str | None = None,
    max_distinct_values: int = 15,
    max_cardinality_for_enum: int = 20,
    sample_limit_rows: int = 50000,
) -> dict[str, Any]:
    inspector = inspect(engine)
    table_names = inspector.get_table_names(schema=schema)

    tables: list[dict[str, Any]] = []
    foreign_keys: list[str] = []

    with engine.connect() as conn:
        for table in table_names:
            qualified = f'"{schema}"."{table}"' if schema else f'"{table}"'
            cols = inspector.get_columns(table, schema=schema)
            fks = inspector.get_foreign_keys(table, schema=schema)

            for fk in fks:
                constrained = ", ".join(fk.get("constrained_columns") or [])
                ref_table = fk.get("referred_table")
                ref_cols = ", ".join(fk.get("referred_columns") or [])
                if constrained and ref_table and ref_cols:
                    foreign_keys.append(f"{table}.{constrained} -> {ref_table}.{ref_cols}")

            total_rows = int(
                conn.execute(text(f"SELECT COUNT(*) FROM {qualified}")).scalar() or 0
            )

            enriched_cols: list[dict[str, Any]] = []
            for col in cols:
                col_name = col["name"]
                col_type = str(col.get("type", ""))
                q_col = f'"{col_name}"'

                null_count = 0
                distinct_vals: list[str] | None = None

                if total_rows > 0:
                    null_count = int(
                        conn.execute(
                            text(f"SELECT COUNT(*) FROM {qualified} WHERE {q_col} IS NULL")
                        ).scalar()
                        or 0
                    )

                    is_textish = any(
                        token in col_type.upper()
                        for token in ("CHAR", "TEXT", "VARCHAR", "ENUM", "BOOL")
                    )
                    if is_textish and not col_name.lower().endswith("_id"):
                        # Bounded cardinality check to avoid heavy scans on huge tables
                        sub = (
                            f"(SELECT {q_col} FROM {qualified} "
                            f"WHERE {q_col} IS NOT NULL LIMIT {sample_limit_rows}) s"
                        )
                        approx_distinct = int(
                            conn.execute(
                                text(
                                    f"SELECT COUNT(DISTINCT {q_col}) FROM {sub} "
                                    f"HAVING COUNT(DISTINCT {q_col}) <= :cap"
                                ),
                                {"cap": max_cardinality_for_enum},
                            ).scalar()
                            or 0
                        )
                        if 0 < approx_distinct <= max_cardinality_for_enum:
                            rows = conn.execute(
                                text(
                                    f"SELECT DISTINCT {q_col} FROM {qualified} "
                                    f"WHERE {q_col} IS NOT NULL "
                                    f"ORDER BY {q_col} LIMIT :lim"
                                ),
                                {"lim": max_distinct_values},
                            ).fetchall()
                            distinct_vals = [str(r[0]) for r in rows]

                null_rate_pct = (
                    round((null_count / total_rows) * 100, 1) if total_rows else 0.0
                )
                enriched_cols.append(
                    {
                        "name": col_name,
                        "type": col_type,
                        "nullable": bool(col.get("nullable", True)),
                        "null_rate_pct": null_rate_pct,
                        "distinct_values": distinct_vals,
                    }
                )

            tables.append(
                {
                    "name": table,
                    "row_count": total_rows,
                    "columns": enriched_cols,
                }
            )

    return {"tables": tables, "foreign_keys": foreign_keys}


def format_schema_for_prompt(enriched: dict[str, Any]) -> str:
    lines: list[str] = ["DATABASE SCHEMA (ENRICHED):"]

    for t in enriched.get("tables", []):
        lines.append(f"\nTable `{t['name']}` (~{t['row_count']} rows):")
        for c in t["columns"]:
            meta = f"null_rate={c['null_rate_pct']}%"
            if c.get("distinct_values") is not None:
                vals = ", ".join(repr(v) for v in c["distinct_values"])
                meta += f", values=[{vals}]"
            lines.append(f"  - {c['name']} ({c['type']}) [{meta}]")

    fks = enriched.get("foreign_keys", [])
    if fks:
        lines.append("\nFOREIGN KEY JOIN PATHS:")
        for fk in fks:
            lines.append(f"  - {fk}")

    return "\n".join(lines)