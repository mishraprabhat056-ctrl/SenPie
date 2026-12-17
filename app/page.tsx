"use client";



import React, { useCallback, useEffect, useRef, useState } from "react";

import {

  Activity,

  BarChart3,

  CheckCircle2,

  Cpu,

  Database,

  Grid3X3,

  LayoutDashboard,

  LineChart as LineChartIcon,

  Microscope,

  PieChart as PieChartIcon,

  Plus,

  Send,

  Sparkles,

  Table as TableIcon,

  TrendingUp,

  Download,

  ArrowUp,

  ArrowDown,

  RotateCcw,

  Presentation,

  Image as ImageIcon,

} from "lucide-react";

import PptxGenJS from "pptxgenjs";

import { Button } from "@/components/ui/button";

import { Badge } from "@/components/ui/badge";

import { ScrollArea } from "@/components/ui/scroll-area";

import { Separator } from "@/components/ui/separator";

import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";

import {

  Tooltip,

  TooltipContent,

  TooltipTrigger,

} from "@/components/ui/tooltip";

import { DynamicVisualizer } from "@/components/charts/dynamic-visualizer";

import { ChartConfig, ChartType, ChatMessage } from "@/types/dashboard";



const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";



const VIVID_HEX = ["8B5CF6", "10B981", "F59E0B", "06B6D4", "F43F5E", "6366F1"];



type Kpi = { label: string; value: string; delta?: string };

type DbInfo = {

  connected: boolean;

  name?: string | null;

  database?: string | null;

  table_count: number;

  row_count: number;

  error?: string;

};

type ConnectionConfig = {

  dbUrl: string;

  groqApiKey: string;

};

type ActiveView = "canvas" | "sources";



const formatCount = (n: number) =>

  n >= 1_000_000

    ? `${(n / 1_000_000).toFixed(1)}M`

    : n >= 1_000

    ? `${Math.round(n / 1_000)}k`

    : `${n}`;



const CHART_OPTIONS: { type: ChartType; label: string; icon: React.ReactNode }[] = [

  { type: "bar", label: "Column", icon: <BarChart3 className="h-3.5 w-3.5" /> },

  { type: "line", label: "Line", icon: <LineChartIcon className="h-3.5 w-3.5" /> },

  { type: "area", label: "Area", icon: <Activity className="h-3.5 w-3.5" /> },

  { type: "pie", label: "Pie", icon: <PieChartIcon className="h-3.5 w-3.5" /> },

  { type: "donut", label: "Donut", icon: <PieChartIcon className="h-3.5 w-3.5" /> },

  { type: "dumbbell", label: "Dumbbell", icon: <TrendingUp className="h-3.5 w-3.5" /> },

  { type: "heatmap", label: "Heatmap", icon: <Grid3X3 className="h-3.5 w-3.5" /> },

];



type TableColumn = { key: string; label: string; numeric: boolean };

type TableData = {

  title?: string;

  columns: TableColumn[];

  rows: Record<string, unknown>[];

  total_rows: number;

  capped: boolean;

};

type CanvasTab = "charts" | "table";



type DeckSlide = {

  id: string;

  kind: "chart" | "table";

  chart?: ChartConfig;

  chartType?: ChartType;

  table?: TableData;

  summary?: string;

  included: boolean;

};



const formatCell = (value: unknown, numeric: boolean) => {

  if (value === null || value === undefined) return "—";

  if (numeric && typeof value === "number") {

    return value.toLocaleString(undefined, { maximumFractionDigits: 2 });

  }

  return String(value);

};



async function svgToColorfulPngDataUrl(svg: SVGSVGElement, scale = 3): Promise<string> {

  const rect = svg.getBoundingClientRect();

  const width = Math.max(1, Math.round(rect.width || Number(svg.getAttribute("width")) || 900));

  const height = Math.max(1, Math.round(rect.height || Number(svg.getAttribute("height")) || 460));



  const cloned = svg.cloneNode(true) as SVGSVGElement;

  cloned.setAttribute("xmlns", "http://www.w3.org/2000/svg");

  cloned.setAttribute("width", String(width));

  cloned.setAttribute("height", String(height));



  const serialized = new XMLSerializer().serializeToString(cloned);

  const svgBlob = new Blob([serialized], { type: "image/svg+xml;charset=utf-8" });

  const url = URL.createObjectURL(svgBlob);



  try {

    const img = await new Promise<HTMLImageElement>((resolve, reject) => {

      const image = new Image();

      image.onload = () => resolve(image);

      image.onerror = reject;

      image.src = url;

    });



    const canvas = document.createElement("canvas");

    canvas.width = width * scale;

    canvas.height = height * scale;

    const ctx = canvas.getContext("2d");

    if (!ctx) throw new Error("Canvas context unavailable");



    ctx.fillStyle = "#09090b";

    ctx.fillRect(0, 0, canvas.width, canvas.height);

    ctx.scale(scale, scale);

    ctx.drawImage(img, 0, 0, width, height);



    return canvas.toDataURL("image/png");

  } finally {

    URL.revokeObjectURL(url);

  }

}



function ResultTable({ data }: { data: TableData }) {

  const [sort, setSort] = useState<{ key: string; dir: "asc" | "desc" } | null>(null);



  const rows = React.useMemo(() => {

    if (!sort) return data.rows;

    const col = data.columns.find((c) => c.key === sort.key);

    const sorted = [...data.rows].sort((a, b) => {

      const av = a[sort.key];

      const bv = b[sort.key];

      if (av === null || av === undefined) return 1;

      if (bv === null || bv === undefined) return -1;

      return col?.numeric

        ? Number(av) - Number(bv)

        : String(av).localeCompare(String(bv));

    });

    return sort.dir === "asc" ? sorted : sorted.reverse();

  }, [data, sort]);



  const toggleSort = (key: string) =>

    setSort((prev) =>

      prev?.key === key

        ? prev.dir === "asc"

          ? { key, dir: "desc" }

          : null

        : { key, dir: "asc" }

    );



  const downloadCsv = () => {

    const esc = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;

    const csv = [

      data.columns.map((c) => esc(c.label)).join(","),

      ...rows.map((r) => data.columns.map((c) => esc(r[c.key])).join(",")),

    ].join("\n");

    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8;" }));

    const link = document.createElement("a");

    link.href = url;

    link.download = "senpie-result.csv";

    link.click();

    URL.revokeObjectURL(url);

  };



  return (

    <div className="space-y-3">

      <div className="flex items-center justify-between">

        <p className="text-[11px] text-zinc-500 font-mono">

          {data.total_rows} rows{data.capped ? " (capped)" : ""} • click a header to sort

        </p>

        <button

          type="button"

          onClick={downloadCsv}

          className="inline-flex items-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-zinc-300 hover:border-zinc-700 hover:text-zinc-100 transition-colors"

        >

          <Download className="h-3.5 w-3.5" />

          CSV

        </button>

      </div>

      <div className="max-h-[460px] overflow-auto rounded-lg border border-zinc-800">

        <table className="w-full border-collapse text-xs">

          <thead className="sticky top-0 bg-zinc-900">

            <tr>

              {data.columns.map((col) => (

                <th

                  key={col.key}

                  onClick={() => toggleSort(col.key)}

                  className={`cursor-pointer select-none whitespace-nowrap border-b border-zinc-800 px-3 py-2 font-medium text-zinc-300 hover:text-white ${

                    col.numeric ? "text-right" : "text-left"

                  }`}

                >

                  <span className="inline-flex items-center gap-1">

                    {col.label}

                    {sort?.key === col.key &&

                      (sort.dir === "asc" ? (

                        <ArrowUp className="h-3 w-3 text-indigo-400" />

                      ) : (

                        <ArrowDown className="h-3 w-3 text-indigo-400" />

                      ))}

                  </span>

                </th>

              ))}

            </tr>

          </thead>

          <tbody>

            {rows.map((row, i) => (

              <tr key={i} className="border-b border-zinc-800/60 hover:bg-zinc-900/60">

                {data.columns.map((col) => (

                  <td

                    key={col.key}

                    className={`px-3 py-2 text-zinc-300 ${

                      col.numeric ? "text-right font-mono" : "text-left"

                    }`}

                  >

                    {formatCell(row[col.key], col.numeric)}

                  </td>

                ))}

              </tr>

            ))}

          </tbody>

        </table>

      </div>

    </div>

  );

}



type VizMode = "auto" | ChartType;



const WELCOME_MESSAGE: ChatMessage = {

  id: "welcome-1",

  role: "assistant",

  content:

    "Welcome to SenPie, your personal data analyst. Switch chart types above the canvas anytime, export native charts to PowerPoint, or toggle Deep Research mode below.",

  timestamp: "Just now",

};



export default function SenPieDashboard() {

  const [activeView, setActiveView] = useState<ActiveView>("canvas");

  const [connConfig, setConnConfig] = useState<ConnectionConfig>({

    dbUrl: "",

    groqApiKey: "",

  });

  const [draftDbUrl, setDraftDbUrl] = useState("");

  const [draftGroqKey, setDraftGroqKey] = useState("");

  const [sourceFeedback, setSourceFeedback] = useState<{

    ok: boolean;

    message: string;

  } | null>(null);

  const [testingConn, setTestingConn] = useState(false);



  const [inputQuery, setInputQuery] = useState("");

  const [deepResearch, setDeepResearch] = useState(false);

  const [selectedChartType, setSelectedChartType] = useState<ChartType>("bar");

  const [vizMode, setVizMode] = useState<VizMode>("auto");

  const [chartConfig, setChartConfig] = useState<ChartConfig | null>(null);

  const [latestSummary, setLatestSummary] = useState<string>("");

  const [dbInfo, setDbInfo] = useState<DbInfo | null>(null);

  const [kpis, setKpis] = useState<Kpi[]>([]);

  const [kpisLoading, setKpisLoading] = useState(true);

  const [tableData, setTableData] = useState<TableData | null>(null);

  const [canvasTab, setCanvasTab] = useState<CanvasTab>("charts");

  const [messages, setMessages] = useState<ChatMessage[]>([WELCOME_MESSAGE]);

  const [exportingPptx, setExportingPptx] = useState(false);



  const [chartHistory, setChartHistory] = useState<

    { chart: ChartConfig; summary?: string }[]

  >([]);



  const [deckSlides, setDeckSlides] = useState<DeckSlide[]>([]);



  const getSlideKey = (slide: DeckSlide) => {

    if (slide.kind === "table" && slide.table) {

      return `table::${slide.table.title ?? "Query Result"}::${slide.table.total_rows}`;

    }

    if (slide.chart) {

      return `chart::${slide.chart.title}::${slide.chart.xAxisKey}::${slide.chartType}`;

    }

    return "";

  };



  const getCurrentSlideKey = () => {

    if (canvasTab === "table" && tableData) {

      return `table::${tableData.title ?? "Query Result"}::${tableData.total_rows}`;

    }

    if (canvasTab === "charts" && chartConfig) {

      return `chart::${chartConfig.title}::${chartConfig.xAxisKey}::${selectedChartType}`;

    }

    return null;

  };



  const isCurrentSlidePinned = () => {

    const activeKey = getCurrentSlideKey();

    if (!activeKey) return false;

    return deckSlides.some((s) => getSlideKey(s) === activeKey);

  };



  const togglePinCurrentSlide = () => {

    const activeKey = getCurrentSlideKey();

    if (!activeKey) return;



    setDeckSlides((prev) => {

      const exists = prev.some((s) => getSlideKey(s) === activeKey);

      if (exists) {

        return prev.filter((s) => getSlideKey(s) !== activeKey);

      }



      if (canvasTab === "table" && tableData) {

        return [

          ...prev,

          {

            id: "slide-" + Date.now() + "-" + Math.random().toString(36).slice(2, 6),

            kind: "table",

            table: tableData,

            summary: latestSummary || undefined,

            included: true,

          },

        ];

      }



      if (chartConfig) {

        return [

          ...prev,

          {

            id: "slide-" + Date.now() + "-" + Math.random().toString(36).slice(2, 6),

            kind: "chart",

            chart: chartConfig,

            chartType: selectedChartType,

            summary: latestSummary || undefined,

            included: true,

          },

        ];

      }



      return prev;

    });

  };



  const toggleSlideIncluded = (slideId: string) => {

    setDeckSlides((prev) =>

      prev.map((s) => (s.id === slideId ? { ...s, included: !s.included } : s))

    );

  };



  const updateDeckSlideType = (slideId: string, nextType: ChartType) => {

    setDeckSlides((prev) =>

      prev.map((s) => (s.id === slideId ? { ...s, chartType: nextType } : s))

    );

  };



  const chartBoxRef = useRef<HTMLDivElement | null>(null);



  const loadOverview = useCallback(

    async (override?: ConnectionConfig) => {

      const active = override ?? connConfig;

      setKpisLoading(true);

      try {

        const params = new URLSearchParams();

        if (active.dbUrl.trim()) params.set("db_url", active.dbUrl.trim());

        const qs = params.toString() ? `?${params.toString()}` : "";

        const res = await fetch(`${API_URL}/api/db-info${qs}`);

        const raw = await res.json();

        setDbInfo({

          connected: Boolean(raw.connected),

          name: raw.name ?? raw.database ?? null,

          table_count: Number(raw.table_count ?? 0),

          row_count: Number(raw.row_count ?? 0),

          error: raw.error ?? raw.detail,

        });

      } catch {

        setDbInfo({ connected: false, name: null, table_count: 0, row_count: 0 });

      }



      try {

        const params = new URLSearchParams();

        if (active.dbUrl.trim()) params.set("db_url", active.dbUrl.trim());

        if (active.groqApiKey.trim()) params.set("groq_api_key", active.groqApiKey.trim());

        const qs = params.toString() ? `?${params.toString()}` : "";

        const res = await fetch(`${API_URL}/api/kpis${qs}`);

        const data = await res.json();

        setKpis(data.kpis ?? []);

      } catch {

        setKpis([]);

      } finally {

        setKpisLoading(false);

      }

    },

    [connConfig]

  );



  useEffect(() => {

    loadOverview();

  }, [loadOverview]);



  const handleSaveDataSources = async (e: React.FormEvent) => {

    e.preventDefault();

    setSourceFeedback(null);

    const trimmedDb = draftDbUrl.trim();

    const trimmedKey = draftGroqKey.trim();



    if (

      trimmedDb &&

      !trimmedDb.startsWith("postgresql://") &&

      !trimmedDb.startsWith("postgres://")

    ) {

      setSourceFeedback({

        ok: false,

        message: "Connection string must start with postgresql:// or postgres://",

      });

      return;

    }



    setTestingConn(true);

    try {

      const params = new URLSearchParams();

      if (trimmedDb) params.set("db_url", trimmedDb);

      const qs = params.toString() ? `?${params.toString()}` : "";

      const res = await fetch(`${API_URL}/api/db-info${qs}`);

      const data = await res.json();



      if (!res.ok || !data.connected) {

        setSourceFeedback({

          ok: false,

          message: data.detail || data.error || "Could not connect to that PostgreSQL URL.",

        });

        return;

      }



      const nextCfg = { dbUrl: trimmedDb, groqApiKey: trimmedKey };

      setConnConfig(nextCfg);

      setSourceFeedback({

        ok: true,

        message: `Connected to ${data.database || data.name || "PostgreSQL"} (${data.table_count ?? 0} tables).`,

      });

      await loadOverview(nextCfg);

    } catch {

      setSourceFeedback({

        ok: false,

        message: "Could not reach backend on http://localhost:8000.",

      });

    } finally {

      setTestingConn(false);

    }

  };



  const handleResetSources = async () => {

    setDraftDbUrl("");

    setDraftGroqKey("");

    const empty = { dbUrl: "", groqApiKey: "" };

    setConnConfig(empty);

    setSourceFeedback({ ok: true, message: "Reset to backend/.env defaults." });

    await loadOverview(empty);

  };



  const findMainSvg = (): SVGSVGElement | null => {

    if (!chartBoxRef.current) return null;

    const svgs = Array.from(chartBoxRef.current.querySelectorAll("svg"));

    if (!svgs.length) return null;

    return svgs.reduce((best, cur) =>

      cur.clientWidth * cur.clientHeight > best.clientWidth * best.clientHeight ? cur : best

    );

  };



  const handleDownloadPng = async () => {

    const svg = findMainSvg();

    if (!svg) return;

    const dataUrl = await svgToColorfulPngDataUrl(svg, 3);

    const link = document.createElement("a");

    link.href = dataUrl;

    link.download = `${(chartConfig?.title || "senpie-chart")

      .toLowerCase()

      .replace(/[^a-z0-9]+/g, "-")}.png`;

    link.click();

  };



  const handleExportNativePptx = async () => {

    const includedSlides = deckSlides.filter((s) => s.included);



    const slidesToBuild: {

      chart?: ChartConfig;

      chartType?: ChartType;

      table?: TableData;

      summary?: string;

    }[] =

      deckSlides.length > 0

        ? includedSlides.map((s) =>

            s.kind === "table"

              ? { table: s.table, summary: s.summary }

              : { chart: s.chart, chartType: s.chartType, summary: s.summary }

          )

        : chartConfig || tableData

        ? [

            {

              chart: canvasTab === "charts" && chartConfig ? chartConfig : undefined,

              chartType: selectedChartType,

              table: canvasTab === "table" ? tableData ?? undefined : undefined,

              summary: latestSummary,

            },

          ]

        : [];



    if (slidesToBuild.length === 0) return;

    setExportingPptx(true);



    try {

      const pptx = new PptxGenJS();

      pptx.layout = "LAYOUT_WIDE";



      for (let i = 0; i < slidesToBuild.length; i++) {

        const item = slidesToBuild[i];

        const effectiveType = item.chartType || item.chart?.type || "bar";

        const slide = pptx.addSlide();

        slide.background = { color: "09090B" };



        const rawTitle =

          item.chart?.title || item.table?.title || "SenPie Analytics Slide";

        const heading =

          slidesToBuild.length > 1

            ? "Slide " + (i + 1) + " of " + slidesToBuild.length + " - " + rawTitle

            : rawTitle;

        const subheading =

          item.chart?.description ||

          (item.table ? String(item.table.total_rows) + " rows" : "");



        slide.addText(heading, {

          x: 0.6,

          y: 0.35,

          w: 12.1,

          h: 0.45,

          fontSize: 20,

          bold: true,

          color: "F4F4F5",

        });



        if (subheading) {

          slide.addText(subheading, {

            x: 0.6,

            y: 0.82,

            w: 12.1,

            h: 0.3,

            fontSize: 12,

            color: "A1A1AA",

          });

        }



        if (item.chart && item.chart.data.length > 0) {

          const xKey = item.chart.xAxisKey;

          const fallbackKey =

            Object.keys(item.chart.data[0]).find((k) => k !== xKey) || "value";

          const seriesCols =

            item.chart.dataKeys.length > 0

              ? item.chart.dataKeys

              : [{ key: fallbackKey, label: "Value", color: "#8b5cf6" }];



          const labels = item.chart.data.map((row) => String(row[xKey] ?? ""));

          const chartSeries = seriesCols.map((dk) => ({

            name: dk.label || dk.key,

            labels,

            values: item.chart!.data.map((row) => {

              const num = Number(row[dk.key]);

              return Number.isFinite(num) ? num : 0;

            }),

          }));



          const pptxChartType =

            effectiveType === "line"

              ? pptx.ChartType.line

              : effectiveType === "area"

              ? pptx.ChartType.area

              : effectiveType === "pie" || effectiveType === "donut"

              ? pptx.ChartType.pie

              : pptx.ChartType.bar;



          const colors = seriesCols.map(

            (dk, cIdx) =>

              (dk.color || "").split("#").join("") ||

              VIVID_HEX[cIdx % VIVID_HEX.length]

          );



          slide.addChart(pptxChartType, chartSeries, {

            x: 0.6,

            y: 1.25,

            w: item.summary ? 8.1 : 12.1,

            h: 4.6,

            chartColors: colors,

            showLegend:

              seriesCols.length > 1 ||

              effectiveType === "pie" ||

              effectiveType === "donut",

            legendPos: "b",

            legendColor: "E4E4E7",

            showValue: true,

            dataLabelColor: "F4F4F5",

            dataLabelFontSize: 9,

            catAxisLineShow: true,

            valAxisLineShow: true,

            catAxisLabelColor: "E4E4E7",

            valAxisLabelColor: "E4E4E7",

            catAxisLabelFontSize: 10,

            valAxisLabelFontSize: 10,

          });



          if (item.summary) {

            slide.addText("Key Insights", {

              x: 8.95,

              y: 1.25,

              w: 3.75,

              h: 0.35,

              fontSize: 14,

              bold: true,

              color: "818CF8",

            });

            slide.addText(item.summary, {

              x: 8.95,

              y: 1.68,

              w: 3.75,

              h: 4.15,

              fontSize: 11,

              color: "E4E4E7",

              valign: "top",

            });

          }

        } else if (item.table && item.table.columns.length > 0) {

          const headers = item.table.columns.map((c) => c.label);

          const body = item.table.rows

            .slice(0, 15)

            .map((r) =>

              item.table!.columns.map((c) => formatCell(r[c.key], c.numeric))

            );

          slide.addTable([headers, ...body], {

            x: 0.6,

            y: 1.25,

            w: 12.1,

            fontSize: 10,

            color: "E4E4E7",

            fill: { color: "18181B" },

            border: { pt: 0.5, color: "27272A" },

          });

        }

      }



      await pptx.writeFile({ fileName: "senpie-deck.pptx" });

    } finally {

      setExportingPptx(false);

    }

  };



  const shownKpis: Kpi[] = kpis.length

    ? kpis

    : [1, 2, 3].map((n) => ({

        label: kpisLoading ? "Loading metric…" : "No metric yet",

        value: "—",

      }));



  const handleSendMessage = async (e: React.FormEvent) => {

    e.preventDefault();

    if (!inputQuery.trim()) return;



    const userQuery = inputQuery;

    const isDeep = deepResearch;



    const userMsg: ChatMessage = {

      id: `user-${Date.now()}`,

      role: "user",

      content: userQuery,

      timestamp: "Now",

      isDeepResearch: isDeep,

    };



    setMessages((prev) => [...prev, userMsg]);

    setInputQuery("");



    try {

      const response = await fetch(`${API_URL}/api/chat`, {

        method: "POST",

        headers: { "Content-Type": "application/json" },

        body: JSON.stringify({

          query: userQuery,

          deep_research: isDeep,

          visualization: vizMode,

          db_url: connConfig.dbUrl.trim() || null,

          groq_api_key: connConfig.groqApiKey.trim() || null,

        }),

      });



      if (!response.ok) {

        throw new Error(`Server responded with ${response.status}`);

      }



      const data = await response.json();



      const aiReply: ChatMessage = {

        id: `ai-${Date.now() + 1}`,

        role: "assistant",

        content: data.answer,

        timestamp: "Now",

        isDeepResearch: isDeep,

        researchSteps: data.research_steps,

      };



      setMessages((prev) => [...prev, aiReply]);

      if (data.answer) setLatestSummary(data.answer);



      if (data.table || data.chart) {

        if (data.chart) {

          const incomingChart = data.chart as ChartConfig;

          setChartHistory((prev) => {

            const last = prev[prev.length - 1];

            const sameTitle = last?.chart.title === incomingChart.title;

            const sameRows =

              JSON.stringify(last?.chart.data ?? []) ===

              JSON.stringify(incomingChart.data ?? []);

            if (sameTitle && sameRows) return prev;

            return [

              ...prev,

              { chart: incomingChart, summary: data.answer || undefined },

            ];

          });

        }

        setChartConfig((data.chart as ChartConfig) ?? null);

        setTableData((data.table as TableData) ?? null);

        setCanvasTab(data.display === "chart" ? "charts" : "table");

      }



      const serverType = CHART_OPTIONS.find((o) => o.type === data.chart?.type)?.type;

      if (serverType) {

        setSelectedChartType(serverType);

        if (vizMode !== "auto" && vizMode !== serverType) setVizMode(serverType);

      }

    } catch (error) {

      console.error("Backend connection error:", error);

      const errorReply: ChatMessage = {

        id: `ai-${Date.now() + 1}`,

        role: "assistant",

        content:

          "⚠️ Error: Could not connect to the SenPie backend server. Make sure FastAPI is running on port 8000.",

        timestamp: "Now",

      };

      setMessages((prev) => [...prev, errorReply]);

    }

  };



  return (

    <div className="flex h-screen w-full overflow-hidden bg-zinc-950 text-zinc-100 font-sans">

      {/* 1. LEFT SIDEBAR */}

      <aside className="hidden md:flex w-64 flex-col border-r border-zinc-800/80 bg-zinc-900/40">

        <div className="flex h-14 items-center gap-2.5 px-4 border-b border-zinc-800/80">

          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600 text-white shadow-sm shadow-indigo-500/20">

            <Cpu className="h-4 w-4" />

          </div>

          <span className="font-semibold text-sm tracking-tight text-zinc-100">

            Sen<span className="text-indigo-400">Pie</span>

          </span>

        </div>



        <div className="flex-1 px-3 py-4 space-y-6">

          <div className="space-y-1">

            <p className="px-2 text-[11px] font-medium uppercase tracking-wider text-zinc-500">

              Workspace

            </p>

            <Button

              variant={activeView === "canvas" ? "secondary" : "ghost"}

              onClick={() => setActiveView("canvas")}

              className={`w-full justify-start gap-2.5 ${

                activeView === "canvas"

                  ? "bg-zinc-800/70 text-zinc-100 hover:bg-zinc-800"

                  : "text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800/40"

              }`}

            >

              <LayoutDashboard className="h-4 w-4 text-indigo-400" />

              Active Canvas

            </Button>

            <Button

              variant={activeView === "sources" ? "secondary" : "ghost"}

              onClick={() => {

                setDraftDbUrl(connConfig.dbUrl);

                setDraftGroqKey(connConfig.groqApiKey);

                setSourceFeedback(null);

                setActiveView("sources");

              }}

              className={`w-full justify-start gap-2.5 ${

                activeView === "sources"

                  ? "bg-zinc-800/70 text-zinc-100 hover:bg-zinc-800"

                  : "text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800/40"

              }`}

            >

              <Database className="h-4 w-4 text-indigo-400" />

              Data Sources

            </Button>

          </div>



          <Separator className="bg-zinc-800/80" />



          <div className="space-y-2 px-2">

            <div className="flex items-center justify-between">

              <span className="text-[11px] font-medium uppercase tracking-wider text-zinc-500">

                Connected DB

              </span>

              <Badge

                variant="outline"

                className="border-emerald-500/30 bg-emerald-500/10 text-emerald-400 text-[10px] px-1.5 py-0"

              >

                {dbInfo ? (dbInfo.connected ? "Ready" : "Offline") : "Checking"}

              </Badge>

            </div>

            <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-2.5 text-xs">

              <p className="font-medium text-zinc-200 truncate">

                {dbInfo?.connected ? dbInfo.name : "No database connected"}

              </p>

              <p className="text-zinc-500 mt-0.5 font-mono text-[11px]">

                {dbInfo?.connected

                  ? `${dbInfo.table_count} tables • ${formatCount(dbInfo.row_count)} rows`

                  : dbInfo?.error ?? "Check DATABASE_URL in backend/.env"}

              </p>

              {(connConfig.dbUrl || connConfig.groqApiKey) && (

                <p className="text-indigo-400 mt-1 text-[10px] font-mono">

                  Custom session config active

                </p>

              )}

            </div>

          </div>

        </div>



        <div className="p-3 border-t border-zinc-800/80">

          <Button

            variant="outline"

            onClick={() => {

              setActiveView("canvas");

              setMessages([WELCOME_MESSAGE]);

              setChartConfig(null);

              setTableData(null);

              setLatestSummary("");

              setCanvasTab("charts");

              setChartHistory([]);

              setDeckSlides([]);

            }}

            className="w-full justify-start gap-2 border-zinc-800 bg-zinc-900/50 text-zinc-300 hover:bg-zinc-800 hover:text-white"

          >

            <Plus className="h-4 w-4" />

            New Analysis

          </Button>

        </div>

      </aside>



      {/* 2. CENTER PANEL */}

      <main className="flex-1 flex flex-col min-w-0 bg-zinc-950 overflow-y-auto">

        <header className="flex h-14 items-center justify-between border-b border-zinc-800/80 px-6">

          <div className="flex items-center gap-3">

            <h1 className="text-sm font-medium text-zinc-100">

              {activeView === "sources" ? "Data Sources & API Keys" : "Analytics Overview"}

            </h1>

            <Badge

              variant="secondary"

              className="bg-zinc-900 text-zinc-400 border border-zinc-800 font-mono text-[11px]"

            >

              {dbInfo?.connected ? "Live" : "Offline"}

            </Badge>

          </div>



          {activeView === "canvas" ? (

            <div className="flex items-center gap-2">

              <button

                type="button"

                onClick={handleDownloadPng}

                disabled={!chartConfig || canvasTab !== "charts"}

                className="inline-flex items-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-xs font-medium text-zinc-300 hover:border-zinc-700 hover:text-white disabled:opacity-40 disabled:pointer-events-none transition-colors"

              >

                <ImageIcon className="h-3.5 w-3.5" />

                PNG

              </button>



              {((canvasTab === "charts" && chartConfig) ||

                (canvasTab === "table" && tableData)) && (

                <button

                  type="button"

                  onClick={togglePinCurrentSlide}

                  className="inline-flex items-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-xs font-medium text-zinc-200 hover:border-indigo-500/50 hover:text-white transition-colors"

                >

                  {isCurrentSlidePinned() ? "Pinned" : "Pin to Deck"}

                </button>

              )}



              <button

                type="button"

                onClick={handleExportNativePptx}

                disabled={

                  exportingPptx ||

                  (deckSlides.length > 0

                    ? deckSlides.filter((s) => s.included).length === 0

                    : !chartConfig && !tableData)

                }

                className="inline-flex items-center gap-1.5 rounded-md border border-indigo-500/40 bg-indigo-600/20 px-2.5 py-1 text-xs font-medium text-indigo-200 hover:bg-indigo-600/30 disabled:opacity-40 disabled:pointer-events-none transition-colors"

              >

                <Presentation className="h-3.5 w-3.5" />

                {exportingPptx

                  ? "Exporting..."

                  : deckSlides.length > 0

                  ? `Native PPTX (${deckSlides.filter((s) => s.included).length})`

                  : "Native PPTX"}

              </button>



              <Tabs

                value={canvasTab}

                onValueChange={(v) => setCanvasTab(v as CanvasTab)}

                className="w-auto"

              >

                <TabsList className="bg-zinc-900 border border-zinc-800 h-8">

                  <TabsTrigger value="charts" className="text-xs gap-1.5 h-6">

                    <TrendingUp className="h-3.5 w-3.5" />

                    Charts

                  </TabsTrigger>

                  <TabsTrigger value="table" className="text-xs gap-1.5 h-6">

                    <TableIcon className="h-3.5 w-3.5" />

                    Data Grid

                  </TabsTrigger>

                </TabsList>

              </Tabs>

            </div>

          ) : (

            <Button

              variant="ghost"

              size="sm"

              onClick={() => setActiveView("canvas")}

              className="text-xs text-zinc-400 hover:text-white"

            >

              Back to Canvas

            </Button>

          )}

        </header>



        <ScrollArea className="flex-1 p-6 [&_[data-radix-scroll-area-viewport]>div]:!block">

          {activeView === "sources" ? (

            <div className="max-w-2xl mx-auto rounded-xl border border-zinc-800/90 bg-zinc-900/40 p-6 space-y-5">

              <div>

                <h2 className="text-base font-semibold text-zinc-100">

                  Connect Custom PostgreSQL & Groq Key

                </h2>

                <p className="text-xs text-zinc-400 mt-1">

                  Leave either field blank to fall back to{" "}

                  <code className="text-zinc-300">backend/.env</code>.

                </p>

              </div>



              <form onSubmit={handleSaveDataSources} className="space-y-4">

                <div className="space-y-1.5">

                  <label className="block text-xs font-medium text-zinc-300">

                    PostgreSQL Connection URL

                  </label>

                  <input

                    type="text"

                    value={draftDbUrl}

                    onChange={(e) => setDraftDbUrl(e.target.value)}

                    placeholder="postgresql://user:password@host:5432/database"

                    className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-xs font-mono text-zinc-100 placeholder-zinc-600 focus:border-indigo-500 focus:outline-none"

                  />

                </div>



                <div className="space-y-1.5">

                  <label className="block text-xs font-medium text-zinc-300">

                    Groq API Key

                  </label>

                  <input

                    type="password"

                    value={draftGroqKey}

                    onChange={(e) => setDraftGroqKey(e.target.value)}

                    placeholder="gsk_..."

                    className="w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-xs font-mono text-zinc-100 placeholder-zinc-600 focus:border-indigo-500 focus:outline-none"

                  />

                </div>



                {sourceFeedback && (

                  <div

                    className={`rounded-lg border px-3 py-2 text-xs ${

                      sourceFeedback.ok

                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"

                        : "border-rose-500/30 bg-rose-500/10 text-rose-300"

                    }`}

                  >

                    {sourceFeedback.message}

                  </div>

                )}



                <div className="flex items-center gap-3 pt-1">

                  <Button

                    type="submit"

                    disabled={testingConn}

                    className="bg-indigo-600 hover:bg-indigo-500 text-white text-xs"

                  >

                    {testingConn ? "Connecting..." : "Test & Apply"}

                  </Button>

                  <Button

                    type="button"

                    variant="outline"

                    onClick={handleResetSources}

                    className="border-zinc-800 bg-zinc-900 text-zinc-300 hover:bg-zinc-800 text-xs gap-1.5"

                  >

                    <RotateCcw className="h-3.5 w-3.5" />

                    Reset to .env

                  </Button>

                </div>

              </form>

            </div>

          ) : (

            <div className="max-w-5xl mx-auto space-y-6">

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">

                {shownKpis.map((kpi, i) => (

                  <div

                    key={`${kpi.label}-${i}`}

                    className="rounded-xl border border-zinc-800/90 bg-zinc-900/40 p-4"

                  >

                    <p className="text-xs text-zinc-400">{kpi.label}</p>

                    <div className="mt-2 flex items-baseline justify-between gap-2">

                      <span className="text-2xl font-semibold tracking-tight font-mono text-zinc-100">

                        {kpi.value}

                      </span>

                      {kpi.delta && (

                        <span className="text-xs font-medium text-emerald-400">

                          {kpi.delta}

                        </span>

                      )}

                    </div>

                  </div>

                ))}

              </div>



              <div className="rounded-xl border border-zinc-800/90 bg-zinc-900/30 p-6">

                <div className="flex flex-col gap-4 pb-6 border-b border-zinc-800/70">

                  <div>

                    <h2 className="text-sm font-semibold text-zinc-100">

                      {canvasTab === "table"

                        ? tableData?.title ?? "Query Result"

                        : chartConfig?.title ?? "Visualization"}

                    </h2>

                    <p className="text-xs text-zinc-400 mt-0.5">

                      {canvasTab === "table" && tableData

                        ? `${tableData.total_rows} rows${tableData.capped ? " (capped)" : ""}`

                        : chartConfig?.description ??

                          "Ask a question in the chat and your chart will appear here."}

                    </p>

                  </div>



                  {canvasTab === "charts" && (

                    <div className="flex flex-wrap items-center rounded-lg border border-zinc-800 bg-zinc-950 p-1 gap-1 self-start max-w-full">

                      {CHART_OPTIONS.map((option) => {

                        const isActive = selectedChartType === option.type;

                        return (

                          <Tooltip key={option.type}>

                            <TooltipTrigger asChild>

                              <button

                                type="button"

                                onClick={() => {

                                  setSelectedChartType(option.type);

                                  setVizMode(option.type);

                                }}

                                className={`flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-all ${

                                  isActive

                                    ? "bg-indigo-600 text-white shadow-sm"

                                    : "text-zinc-400 hover:text-zinc-100 hover:bg-zinc-900"

                                }`}

                              >

                                {option.icon}

                                <span className="hidden lg:inline">{option.label}</span>

                              </button>

                            </TooltipTrigger>

                            <TooltipContent side="bottom" className="text-xs">

                              Switch to {option.label} View

                            </TooltipContent>

                          </Tooltip>

                        );

                      })}

                    </div>

                  )}

                </div>



                {/* Per-slide PPTX inclusion + chart-type selector tray */}

                {deckSlides.length > 0 && (

                  <div className="mt-4 rounded-lg border border-zinc-800/90 bg-zinc-950/70 p-3 space-y-2">

                    <div className="flex items-center justify-between text-[11px]">

                      <span className="font-medium text-zinc-300">

                        PPTX Slides ({deckSlides.filter((s) => s.included).length} of{" "}

                        {deckSlides.length} included)

                      </span>

                      <button

                        type="button"

                        onClick={() => setDeckSlides([])}

                        className="text-zinc-500 hover:text-zinc-300"

                      >

                        Clear all

                      </button>

                    </div>



                    <div className="flex flex-wrap gap-2">

                      {deckSlides.map((slideItem, idx) => (

                        <div

                          key={slideItem.id}

                          className={`inline-flex items-center gap-2 rounded-md border px-2.5 py-1 text-xs transition-colors ${

                            slideItem.included

                              ? "border-indigo-500/40 bg-zinc-900 text-zinc-200"

                              : "border-zinc-800/70 bg-zinc-950 text-zinc-500 opacity-65"

                          }`}

                        >

                          <input

                            type="checkbox"

                            checked={slideItem.included}

                            onChange={() => toggleSlideIncluded(slideItem.id)}

                            aria-label={`Include slide ${idx + 1} in PPTX`}

                            className="h-3.5 w-3.5 accent-indigo-500 cursor-pointer"

                          />

                          <span className="font-mono text-[10px] text-zinc-500">

                            #{idx + 1}

                          </span>

                          <span className="max-w-[150px] truncate">

                            {slideItem.kind === "table"

                              ? slideItem.table?.title ?? "Query Result"

                              : slideItem.chart?.title}

                          </span>

                          {slideItem.kind === "table" ? (

                            <span className="rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">

                              Data Grid

                            </span>

                          ) : (

                            <select

                              value={slideItem.chartType}

                              onChange={(e) =>

                                updateDeckSlideType(

                                  slideItem.id,

                                  e.target.value as ChartType

                                )

                              }

                              disabled={!slideItem.included}

                              aria-label={`Chart type for slide ${idx + 1}`}

                              className="rounded border border-zinc-700 bg-zinc-950 px-1.5 py-0.5 text-[11px] text-indigo-300 disabled:opacity-40 focus:border-indigo-500 focus:outline-none"

                            >

                              {CHART_OPTIONS.map((opt) => (

                                <option

                                  key={opt.type}

                                  value={opt.type}

                                  className="bg-zinc-900"

                                >

                                  {opt.label}

                                </option>

                              ))}

                            </select>

                          )}

                          <button

                            type="button"

                            onClick={() =>

                              setDeckSlides((prev) =>

                                prev.filter((s) => s.id !== slideItem.id)

                              )

                            }

                            className="text-zinc-500 hover:text-rose-400 text-[11px]"

                            title="Remove slide"

                          >

                            x

                          </button>

                        </div>

                      ))}

                    </div>

                  </div>

                )}



                <div ref={chartBoxRef} className="pt-6">

                  {canvasTab === "table" && tableData ? (

                    <ResultTable data={tableData} />

                  ) : chartConfig ? (

                    <DynamicVisualizer

                      config={chartConfig}

                      activeType={selectedChartType}

                    />

                  ) : (

                    <div className="flex h-72 flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-zinc-800 text-center">

                      <Sparkles className="h-5 w-5 text-indigo-400" />

                      <p className="text-xs text-zinc-400">

                        {tableData

                          ? "This result reads better as a table. Open the Data Grid tab to see it."

                          : "No visualization yet. Ask SenPie Maestro a question about your data."}

                      </p>

                    </div>

                  )}

                </div>

              </div>

            </div>

          )}

        </ScrollArea>

      </main>



      {/* 3. RIGHT PANEL: AI Copilot */}

      <section className="w-full md:w-96 h-full flex flex-col border-l border-zinc-800/80 bg-zinc-900/30">

        <div className="flex h-14 items-center justify-between px-4 border-b border-zinc-800/80">

          <div className="flex items-center gap-2">

            <Sparkles className="h-4 w-4 text-indigo-400" />

            <span className="text-sm font-medium text-zinc-100">

              Sen<span className="text-indigo-400">Pie</span> Maestro

            </span>

          </div>

          {deepResearch ? (

            <Badge className="bg-amber-500/15 text-amber-300 border-amber-500/30 text-[10px]">

              Deep Research ON

            </Badge>

          ) : (

            <Badge className="bg-indigo-500/10 text-indigo-400 border-indigo-500/20 text-[10px]">

              Standard Mode

            </Badge>

          )}

        </div>



        <div className="flex-1 overflow-y-auto p-4 space-y-4 min-h-0">

          <div className="space-y-4">

            {messages.map((msg) => (

              <div

                key={msg.id}

                className={`rounded-xl border p-3.5 text-xs leading-relaxed ${

                  msg.role === "user"

                    ? "bg-indigo-600/15 border-indigo-500/30 text-zinc-100 ml-6"

                    : "bg-zinc-900/80 border-zinc-800 text-zinc-300"

                }`}

              >

                {msg.isDeepResearch && msg.role === "user" && (

                  <div className="flex items-center gap-1 text-[10px] font-medium text-amber-400 mb-1">

                    <Microscope className="h-3 w-3" />

                    Deep Research Requested

                  </div>

                )}



                {msg.researchSteps && msg.researchSteps.length > 0 && (

                  <div className="mb-3 space-y-1.5 rounded-lg border border-amber-500/20 bg-zinc-950/80 p-2.5">

                    <p className="text-[10px] font-semibold uppercase tracking-wider text-amber-400 flex items-center gap-1.5">

                      <Microscope className="h-3 w-3" />

                      Multi-Step Research Trace

                    </p>

                    {msg.researchSteps.map((s, i) => (

                      <div key={i} className="flex items-start gap-2 text-[11px]">

                        <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400 shrink-0 mt-0.5" />

                        <div>

                          <span className="font-medium text-zinc-200">

                            {s.step}:{" "}

                          </span>

                          <span className="text-zinc-400">{s.detail}</span>

                        </div>

                      </div>

                    ))}

                  </div>

                )}



                <p className="whitespace-pre-wrap">{msg.content}</p>

              </div>

            ))}

          </div>

        </div>



        <div className="p-4 border-t border-zinc-800/80 bg-zinc-950/70 space-y-2.5">

          <div className="flex items-center justify-between">

            <Tooltip>

              <TooltipTrigger asChild>

                <button

                  type="button"

                  onClick={() => setDeepResearch(!deepResearch)}

                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11px] font-medium transition-all ${

                    deepResearch

                      ? "border-amber-500/50 bg-amber-500/15 text-amber-300 shadow-sm shadow-amber-500/10"

                      : "border-zinc-800 bg-zinc-900 text-zinc-400 hover:text-zinc-200 hover:border-zinc-700"

                  }`}

                >

                  <Microscope className="h-3.5 w-3.5" />

                  Deep Research

                  <span

                    className={`ml-1 h-1.5 w-1.5 rounded-full ${

                      deepResearch ? "bg-amber-400 animate-pulse" : "bg-zinc-600"

                    }`}

                  />

                </button>

              </TooltipTrigger>

              <TooltipContent side="top" className="text-xs max-w-[220px]">

                Enables multi-step statistical synthesis, anomaly detection, and deep cross-cohort analysis.

              </TooltipContent>

            </Tooltip>



            <select

              value={vizMode}

              onChange={(e) => {

                const mode = e.target.value as VizMode;

                setVizMode(mode);

                if (mode !== "auto") setSelectedChartType(mode);

              }}

              aria-label="Visualization type"

              title="Visualization type"

              className="rounded-full border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-zinc-300 hover:border-zinc-700 focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500"

            >

              <option value="auto" className="bg-zinc-900">Auto</option>

              {CHART_OPTIONS.map((option) => (

                <option key={option.type} value={option.type} className="bg-zinc-900">

                  {option.label}

                </option>

              ))}

            </select>



            <span className="text-[11px] text-zinc-500 font-mono">Fast SQL</span>

          </div>



          <form onSubmit={handleSendMessage} className="relative">

            <input

              type="text"

              value={inputQuery}

              onChange={(e) => setInputQuery(e.target.value)}

              placeholder="Ask a question about your data..."

              className="w-full rounded-xl border border-zinc-800 bg-zinc-900/90 py-2.5 pl-3 pr-10 text-xs text-zinc-100 placeholder-zinc-500 focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500"

            />

            <button

              type="submit"

              className="absolute right-1.5 top-1.5 flex h-7 w-7 items-center justify-center rounded-lg bg-indigo-600 text-white shadow-sm hover:bg-indigo-500 transition-colors"

            >

              <Send className="h-3.5 w-3.5" />

            </button>

          </form>

        </div>

      </section>

    </div>

  );

}