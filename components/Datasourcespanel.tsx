"use client";

import React, { useState } from "react";

export interface ConnectionConfig {
  dbUrl: string;
  groqApiKey: string;
}

interface DataSourcesPanelProps {
  config: ConnectionConfig;
  onChange: (next: ConnectionConfig) => void;
  onApplied?: () => void;
}

export default function DataSourcesPanel({
  config,
  onChange,
  onApplied,
}: DataSourcesPanelProps) {
  const [draftDbUrl, setDraftDbUrl] = useState(config.dbUrl);
  const [draftApiKey, setDraftApiKey] = useState(config.groqApiKey);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [testing, setTesting] = useState(false);

  const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

  const handleSaveAndTest = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMsg(null);
    setStatusMsg(null);

    const trimmedDb = draftDbUrl.trim();
    const trimmedKey = draftApiKey.trim();

    if (
      trimmedDb &&
      !trimmedDb.startsWith("postgresql://") &&
      !trimmedDb.startsWith("postgres://")
    ) {
      setErrorMsg("Connection string must start with postgresql:// or postgres://");
      return;
    }

    setTesting(true);
    try {
      const params = new URLSearchParams();
      if (trimmedDb) params.set("db_url", trimmedDb);

      const res = await fetch(`${apiBase}/api/db-info?${params.toString()}`);
      const data = await res.json();

      if (!res.ok || data.connected === false) {
        setErrorMsg(data.detail || "Could not connect to that PostgreSQL database.");
        return;
      }

      onChange({ dbUrl: trimmedDb, groqApiKey: trimmedKey });
      setStatusMsg(
        `Connected to "${data.database || "database"}" (${data.table_count ?? 0} tables, ${
          data.row_count ?? 0
        } rows).`
      );
      onApplied?.();
    } catch {
      setErrorMsg("Could not reach the FastAPI backend. Make sure uvicorn is running.");
    } finally {
      setTesting(false);
    }
  };

  const handleResetToEnv = () => {
    setDraftDbUrl("");
    setDraftApiKey("");
    onChange({ dbUrl: "", groqApiKey: "" });
    setErrorMsg(null);
    setStatusMsg("Reset to default backend/.env configuration.");
    onApplied?.();
  };

  return (
    <div className="bg-neutral-900 border border-neutral-800 rounded-xl p-6 max-w-2xl">
      <div className="mb-5">
        <h2 className="text-lg font-semibold text-white">Data Sources & API Keys</h2>
        <p className="text-sm text-neutral-400 mt-1">
          Connect any PostgreSQL database and supply your own Groq API key for this session.
          Leave fields blank to use <code className="text-neutral-300">backend/.env</code>.
        </p>
      </div>

      <form onSubmit={handleSaveAndTest} className="space-y-4">
        <div>
          <label className="block text-sm font-medium text-neutral-200 mb-1">
            PostgreSQL Connection String
          </label>
          <input
            type="text"
            value={draftDbUrl}
            onChange={(e) => setDraftDbUrl(e.target.value)}
            placeholder="postgresql://postgres:password@localhost:5432/my_db"
            className="w-full rounded-lg bg-neutral-950 border border-neutral-700 px-3 py-2 text-sm text-white placeholder:text-neutral-500 focus:outline-none focus:border-violet-500"
          />
        </div>

        <div>
          <label className="block text-sm font-medium text-neutral-200 mb-1">
            Groq API Key
          </label>
          <input
            type="password"
            value={draftApiKey}
            onChange={(e) => setDraftApiKey(e.target.value)}
            placeholder="gsk_..."
            className="w-full rounded-lg bg-neutral-950 border border-neutral-700 px-3 py-2 text-sm text-white placeholder:text-neutral-500 focus:outline-none focus:border-violet-500"
          />
        </div>

        {errorMsg && (
          <div className="rounded-lg bg-rose-500/10 border border-rose-500/30 px-3 py-2 text-sm text-rose-300">
            {errorMsg}
          </div>
        )}

        {statusMsg && (
          <div className="rounded-lg bg-emerald-500/10 border border-emerald-500/30 px-3 py-2 text-sm text-emerald-300">
            {statusMsg}
          </div>
        )}

        <div className="flex items-center gap-3 pt-2">
          <button
            type="submit"
            disabled={testing}
            className="px-4 py-2 rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-50 text-sm font-medium text-white transition"
          >
            {testing ? "Testing Connection..." : "Save & Connect"}
          </button>

          <button
            type="button"
            onClick={handleResetToEnv}
            className="px-4 py-2 rounded-lg bg-neutral-800 hover:bg-neutral-700 text-sm font-medium text-neutral-200 transition"
          >
            Use .env Defaults
          </button>
        </div>
      </form>
    </div>
  );
}