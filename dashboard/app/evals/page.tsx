import Link from "next/link";
import { apiGet } from "@/lib/api";
import styles from "../page.module.css";

type EvalReports = {
  items: {
    suite: "orders" | "triage" | "tools";
    mode: string;
    file: string;
    metrics: Record<string, string | number | boolean | null>;
  }[];
};

const suites: Record<string, string> = {
  orders: "Order risk review",
  triage: "Support ticket triage",
  tools: "Tool calling",
};

const percent = new Intl.NumberFormat("en-GB", { style: "percent", maximumFractionDigits: 1 });

function modeLabel(mode: string) {
  const kind = mode.startsWith("live") ? "live model" : "baseline (no LLM)";
  const notes = [
    mode.includes("subset") ? "subset" : null,
    mode.includes("partial") ? "incomplete" : null,
  ].filter(Boolean);
  return notes.length ? `${kind} · ${notes.join(", ")}` : kind;
}

function show(key: string, value: string | number | boolean | null) {
  if (value === null) return "—";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "number" && (key.endsWith("_rate") || key.endsWith("_accuracy"))) {
    return percent.format(value);
  }
  return String(value);
}

export default async function Evals() {
  const reports = await apiGet<EvalReports>("/api/evals/latest").catch(() => null);

  return (
    <main className={styles.main}>
      <Link href="/">Back to review queue</Link>
      <h1>Evaluation results</h1>
      <p>
        Latest report for each suite and mode. CI runs the baseline, and live results are labeled separately.
      </p>
      {reports === null ? (
        <p role="alert">Could not load evaluation reports.</p>
      ) : reports.items.length === 0 ? (
        <p>No reports yet. Run <code>make eval</code>.</p>
      ) : (
        reports.items.map((report) => (
          <section
            key={report.file}
            className={styles.section}
            aria-labelledby={`eval-${report.suite}-${report.mode}`}
          >
            <h2 id={`eval-${report.suite}-${report.mode}`}>
              {suites[report.suite] ?? report.suite} · {modeLabel(report.mode)}
            </h2>
            <dl className={styles.facts}>
              {Object.entries(report.metrics).map(([key, value]) => (
                <div key={key}>
                  <dt>{key.replaceAll("_", " ")}</dt>
                  <dd>{show(key, value)}</dd>
                </div>
              ))}
            </dl>
            <p>Report: <code>{report.file}</code></p>
          </section>
        ))
      )}
    </main>
  );
}
