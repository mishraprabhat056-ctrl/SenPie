"use client";

import React, { useEffect, useState } from "react";

interface SqlEditorPanelProps {
  sql: string | null | undefined;
  apiBaseUrl?: string;
  dbUrl?: string | null;
  title?: string;
  visualization?: string;
  onResult?: (result: {
    sql_executed: string;
    elapsed_ms: number;
    data_results: Record<string, unknown>[];
    chart: Record<string, unknown> | null;
    chart_meta: Record<string, unknown> | null;
    table: Record<string, unknown>;
    display: string;
  }) => void;
}

export function SqlEditorPanel({
  sql,
  apiBaseUrl = "http://localhost:8000",
  dbUrl,
  title = "Custom SQL Query",
  visualization = "auto",
  onResult,
}: SqlEditorPanelProps) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(sql ?? "");
  const [copied, setCopied] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [meta, setMeta] = useState<string | null>(null);

  useEffect(() => {
    if (typeof sql === "string") {
      setDraft(sql);
    }
  }, [sql]);

  if (!sql && !draft) return null;

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(draft);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setError("Could not copy SQL to clipboard.");
    }
  };

  const handleRun = async () => {
    setRunning(true);
    setError(null);
    try {
      const res = await fetch(`${apiBaseUrl}/api/sql/run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          sql: draft,
          title,
          visualization,
          db_url: dbUrl || undefined,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        setError(data?.detail || "SQL execution failed.");
        return;
      }
      setMeta(`${data.data_results?.length ?? 0} rows in ${data.elapsed_ms ?? 0} ms`);
      onResult?.(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Network error running SQL.");
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="mt-3 rounded-xl border border-zinc-800 bg-zinc-950/80">
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        className="flex w-full items-center justify-between px-4 py-2.5 text-left text-xs font-medium text-zinc-300 hover:text-white"
      >
        <span>SQL Editor &amp; Guardrails</span>
        <span className="text-zinc-400">{open ? "Hide" : "Show"}</span>
      </button>

      {open && (
        <div className="border-t border-zinc-800 p-3 space-y-2.5">
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            rows={6}
            spellCheck={false}
            className="w-full rounded-lg border border-zinc-800 bg-zinc-900 p-2.5 font-mono text-xs text-zinc-100 focus:border-violet-500 focus:outline-none"
          />
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleRun}
                disabled={running}
                className="rounded-lg bg-violet-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-violet-500 disabled:opacity-50"
              >
                {running ? "Running..." : "Run SQL"}
              </button>
              <button
                type="button"
                onClick={handleCopy}
                className="rounded-lg border border-zinc-700 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
              >
                {copied ? "Copied" : "Copy SQL"}
              </button>
              {sql && draft !== sql && (
                <button
                  type="button"
                  onClick={() => {
                    setDraft(sql);
                    setError(null);
                  }}
                  className="rounded-lg px-2.5 py-1.5 text-xs text-zinc-400 hover:text-zinc-200"
                >
                  Reset
                </button>
              )}
            </div>
            <div className="text-xs text-zinc-400">
              {meta ?? "Read-only SELECT/WITH · statement timeout"}
            </div>
          </div>
          {error && (
            <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200">
              {error}
            </div>
          )}
        </div>
      )}
    </div>
  );
}