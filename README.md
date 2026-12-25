SenPie is an Full-stack analytics and forecasting platform featuring natural-language SQL generation, multi-grain chart rendering, rolling-origin model tournaments (seasonal_naive, holt_winters, ridge_calendar vs. drift_median_baseline), regime-break detection, cold-start fallbacks, and p10–p90 confidence tiers (attested, cautious, provisional, blocked). An open-source, database-agnostic AI analytics agent that turns natural-language questions into read-only SQL, executive BI visualizations, multi-step deep research insights, and editable PowerPoint decks.Key FeaturesNatural-Language to Read-Only SQL: Translates questions into safe PostgreSQL SELECT / WITH queries with CTEs, window functions (LAG, RANK, ROW_NUMBER, PERCENTILE_CONT), and automated self-correction loops.Multi-Step Deep Research Mode: Runs iterative follow-up queries to surface drivers, outliers, and cohort patterns with an auditable step-by-step trace.TTL-Cached Schema Enrichment: Automatically introspects tables, foreign key join paths, distinct categorical values, and null rates while staying within LLM token budgets.Executive BI Canvas: Interactive Recharts visualizations (bar, line, area, pie, donut, dumbbell, and heatmap) paired with a sortable Data Grid tab and CSV export.Deck Pinning & Native PPTX Export: Pin charts or Data Grids, customize per-slide chart types, toggle slide inclusion, and export high-resolution PNGs or editable .pptx presentations via pptxgenjs.Safety Guardrails: 5-second connection timeouts, strict read-only enforcement, subquery row capping (MAX_ROWS), and chart-vs-table fallback guards.BYO Database & API Key: Switch PostgreSQL URLs and Groq API keys dynamically from the Data Sources panel without restarting the backend.Tech StackLayerTechnologyFrontendNext.js (App Router), React, TypeScript, Tailwind CSS, Recharts, pptxgenjsBackendFastAPI, Python 3.12, SQLAlchemy, PydanticLLMGroq API (openai/gpt-oss-20b by default, OpenAI-compatible client)DatabasePostgreSQL 16 (via Docker Compose or any external Postgres URL)DeploymentDocker & Docker Compose (senpie-db, senpie-backend, senpie-frontend)Quick Start (Docker Compose)1. Clone the repositorygit clone https://github.com/mishraprabhat056-ctrl/sen-pie.git
cd sen-pie
2. Configure environment variablesCopy the example environment file and add your Groq API key:cp .env.example .env
Edit .env:POSTGRES_USER=senpie
POSTGRES_PASSWORD=senpie
POSTGRES_DB=senpie

DATABASE_URL=postgresql://senpie:senpie@db:5432/senpie
GROQ_API_KEY=gsk_your_key_here
GROQ_MODEL=openai/gpt-oss-20b

NEXT_PUBLIC_API_URL=http://localhost:8000
Tip: To query a PostgreSQL instance running on your host machine instead of the bundled senpie-db container, use host.docker.internal:5432 instead of localhost:5432 in DATABASE_URL.3. Build and start the stackdocker compose up --build
(Add -d to run in the background.)4. Open SenPieFrontend Dashboard: http://localhost:3000Backend API Docs: http://localhost:8000/docsHealth Check: http://localhost:8000/Local Development (Without Docker)Backendcd backend
python -m venv .venv
source .venv/bin/activate   # On Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
Frontendnpm install
npm run dev
Project Structuresen-pie/
├── app/
│   └── page.tsx                       # Main dashboard UI, deck pinning & PPTX export
├── components/
│   └── charts/
│       └── dynamic-visualizer.tsx     # Recharts renderer (bar/line/area/pie/donut/dumbbell/heatmap)
├── backend/
│   ├── main.py                        # FastAPI endpoints, schema cache, Deep Research loop
│   ├── database.py                    # Read-only engine & row-capped query runner
│   ├── schema_enrichment.py           # Schema introspection helpers
│   ├── requirements.txt
│   └── Dockerfile
├── Dockerfile                         # Next.js production container
├── docker-compose.yml                 # Orchestrates db, backend, and frontend
├── .env.example
└── README.md
Roadmap[ ] CSV / Excel upload backed by DuckDB or SQLite[ ] Saved analysis sessions & shareable reports[ ] Live read-only SQL Editor with execution timeout guardrailsLicenseMIT License — see LICENSE for details.
