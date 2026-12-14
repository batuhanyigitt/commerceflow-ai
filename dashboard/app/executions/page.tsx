import Link from "next/link";
import { apiGet } from "@/lib/api";
import styles from "../page.module.css";

type Executions = {
  jobs: {
    job_id: number;
    kind: string;
    status: string;
    attempts: number;
    max_attempts: number;
    last_error: string | null;
    created_at: string | null;
  }[];
  attempts: {
    execution_id: number;
    job_id: number;
    attempt: number;
    outcome: string;
    duration_ms: number;
    error: string | null;
    finished_at: string;
  }[];
  llm_calls: {
    call_id: number;
    purpose: string;
    provider: string;
    model: string;
    outcome: string;
    latency_ms: number;
    input_tokens: number | null;
    output_tokens: number | null;
    cost_estimate: string | null;
    created_at: string;
  }[];
};

const jobStatuses: Record<string, string> = {
  queued: "Sırada",
  running: "Çalışıyor",
  done: "Tamamlandı",
  dead: "Dead-letter",
};

const outcomes: Record<string, string> = { succeeded: "Başarılı", retry: "Tekrar denenecek", dead: "Dead-letter" };

const dateFormat = new Intl.DateTimeFormat("tr-TR", {
  dateStyle: "short",
  timeStyle: "medium",
  timeZone: "UTC",
});

function when(value: string | null) {
  return value === null ? "—" : <time dateTime={value}>{dateFormat.format(new Date(value))}</time>;
}

export default async function ExecutionsPage() {
  const data = await apiGet<Executions>("/api/executions?limit=25").catch(() => null);

  return (
    <main className={styles.main}>
      <Link href="/">İnceleme kuyruğuna dön</Link>
      <h1>Çalıştırma geçmişi</h1>
      {data === null ? (
        <p role="alert">Çalıştırma geçmişi yüklenemedi.</p>
      ) : (
        <>
          <section className={styles.section} aria-labelledby="jobs-heading">
            <h2 id="jobs-heading">İşler</h2>
            {data.jobs.length === 0 ? (
              <p>Henüz iş yok.</p>
            ) : (
              <div className={styles.tableWrap} tabIndex={0} role="region" aria-label="İşler">
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th scope="col">İş</th>
                      <th scope="col">Tür</th>
                      <th scope="col">Durum</th>
                      <th scope="col">Deneme</th>
                      <th scope="col">Son hata</th>
                      <th scope="col">Oluşturuldu (UTC)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.jobs.map((job) => (
                      <tr key={job.job_id}>
                        <th scope="row">#{job.job_id}</th>
                        <td>{job.kind}</td>
                        <td>{jobStatuses[job.status] ?? job.status}</td>
                        <td>{job.attempts}/{job.max_attempts}</td>
                        <td className={styles.wrap}>{job.last_error ?? "—"}</td>
                        <td>{when(job.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className={styles.section} aria-labelledby="attempts-heading">
            <h2 id="attempts-heading">Denemeler</h2>
            {data.attempts.length === 0 ? (
              <p>Henüz deneme yok.</p>
            ) : (
              <div className={styles.tableWrap} tabIndex={0} role="region" aria-label="Denemeler">
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th scope="col">İş</th>
                      <th scope="col">Deneme</th>
                      <th scope="col">Sonuç</th>
                      <th scope="col">Süre (ms)</th>
                      <th scope="col">Hata</th>
                      <th scope="col">Bitti (UTC)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.attempts.map((run) => (
                      <tr key={run.execution_id}>
                        <th scope="row">#{run.job_id}</th>
                        <td>{run.attempt}</td>
                        <td>{outcomes[run.outcome] ?? run.outcome}</td>
                        <td>{run.duration_ms}</td>
                        <td className={styles.wrap}>{run.error ?? "—"}</td>
                        <td>{when(run.finished_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className={styles.section} aria-labelledby="llm-heading">
            <h2 id="llm-heading">LLM çağrıları</h2>
            {data.llm_calls.length === 0 ? (
              <p>Henüz LLM çağrısı yok.</p>
            ) : (
              <div className={styles.tableWrap} tabIndex={0} role="region" aria-label="LLM çağrıları">
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th scope="col">Çağrı</th>
                      <th scope="col">Amaç</th>
                      <th scope="col">Model</th>
                      <th scope="col">Sonuç</th>
                      <th scope="col">Gecikme (ms)</th>
                      <th scope="col">Token (girdi / çıktı)</th>
                      <th scope="col">Maliyet (USD)</th>
                      <th scope="col">Zaman (UTC)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.llm_calls.map((call) => (
                      <tr key={call.call_id}>
                        <th scope="row">#{call.call_id}</th>
                        <td>{call.purpose}</td>
                        <td>{call.provider}/{call.model}</td>
                        <td>{call.outcome}</td>
                        <td>{call.latency_ms}</td>
                        <td>{call.input_tokens ?? "—"} / {call.output_tokens ?? "—"}</td>
                        <td>{call.cost_estimate ?? "Fiyat girilmedi"}</td>
                        <td>{when(call.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </main>
  );
}
