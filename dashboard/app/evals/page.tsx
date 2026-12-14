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
  orders: "Sipariş risk incelemesi",
  triage: "Destek talebi sınıflandırma",
  tools: "Araç çağırma",
};

const percent = new Intl.NumberFormat("tr-TR", { style: "percent", maximumFractionDigits: 1 });

function modeLabel(mode: string) {
  const kind = mode.startsWith("live") ? "canlı model" : "baseline (LLM yok)";
  const notes = [
    mode.includes("subset") ? "alt küme" : null,
    mode.includes("partial") ? "yarıda kaldı" : null,
  ].filter(Boolean);
  return notes.length ? `${kind} · ${notes.join(", ")}` : kind;
}

function show(key: string, value: string | number | boolean | null) {
  if (value === null) return "—";
  if (typeof value === "boolean") return value ? "evet" : "hayır";
  if (typeof value === "number" && (key.endsWith("_rate") || key.endsWith("_accuracy"))) {
    return percent.format(value);
  }
  return String(value);
}

export default async function Evals() {
  const reports = await apiGet<EvalReports>("/api/evals/latest").catch(() => null);

  return (
    <main className={styles.main}>
      <Link href="/">İnceleme kuyruğuna dön</Link>
      <h1>Eval sonuçları</h1>
      <p>
        Her test seti ve mod için en yeni rapor. Baseline LLM kullanmaz ve CI&apos;da çalışır; canlı sonuçlar
        ayrı etiketlenir.
      </p>
      {reports === null ? (
        <p role="alert">Eval raporları yüklenemedi.</p>
      ) : reports.items.length === 0 ? (
        <p>Henüz rapor yok. <code>make eval</code> çalıştır.</p>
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
            <p>Rapor: <code>{report.file}</code></p>
          </section>
        ))
      )}
    </main>
  );
}
