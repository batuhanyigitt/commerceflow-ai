import Link from "next/link";
import { apiGet } from "@/lib/api";
import styles from "../page.module.css";

type TicketStatus = "new" | "triaged" | "failed";

type TicketPage = {
  items: {
    ticket_id: number;
    order_id: number | null;
    subject: string;
    status: TicketStatus;
    language: string | null;
    category: string | null;
    priority: string | null;
    summary: string | null;
    suspicious_content: boolean | null;
    draft_reply: string | null;
    warnings: string[];
    error: string | null;
  }[];
  next_before_id: number | null;
};

const statuses: Record<TicketStatus, string> = {
  new: "Sınıflandırma bekliyor",
  triaged: "Sınıflandırıldı",
  failed: "Sınıflandırılamadı",
};

const priorities: Record<string, string> = { low: "Düşük", normal: "Normal", high: "Yüksek" };

export default async function Tickets({ searchParams }: PageProps<"/tickets">) {
  const { status, before_id } = await searchParams;
  const filter = status === "new" || status === "triaged" || status === "failed" ? status : "";
  const query = new URLSearchParams({ limit: "25" });
  if (filter) query.set("status", filter);
  if (
    typeof before_id === "string" && /^[1-9]\d{0,18}$/.test(before_id)
    && BigInt(before_id) <= BigInt("9223372036854775807")
  ) {
    query.set("before_id", before_id);
  }

  const page = await apiGet<TicketPage>(`/api/tickets?${query}`).catch(() => null);
  const next = new URLSearchParams(query);
  next.delete("limit");
  if (page?.next_before_id != null) next.set("before_id", String(page.next_before_id));

  return (
    <main className={styles.main}>
      <Link href="/">İnceleme kuyruğuna dön</Link>
      <h1>Destek talepleri</h1>
      <p>AI yanıt taslağı yazar; buradan hiçbir şey gönderilmez. Taslağı kendi destek aracına kopyala, düzenle ve gönder.</p>
      <form className={styles.filters} action="/tickets">
        <label htmlFor="status">Durum</label>
        <select id="status" name="status" defaultValue={filter}>
          <option value="">Tümü</option>
          {Object.entries(statuses).map(([value, label]) => (
            <option key={value} value={value}>{label}</option>
          ))}
        </select>
        <button type="submit">Filtrele</button>
      </form>

      {page === null ? (
        <p role="alert">Destek talepleri yüklenemedi.</p>
      ) : page.items.length === 0 ? (
        <p>Bu filtreyle eşleşen talep yok.</p>
      ) : (
        <>
          <div className={styles.tableWrap} tabIndex={0} role="region" aria-label="Destek talepleri">
            <table className={styles.table}>
              <thead>
                <tr>
                  <th scope="col">Talep</th>
                  <th scope="col">Konu</th>
                  <th scope="col">Durum</th>
                  <th scope="col">Dil</th>
                  <th scope="col">Kategori</th>
                  <th scope="col">Öncelik</th>
                  <th scope="col">Özet ve taslak</th>
                </tr>
              </thead>
              <tbody>
                {page.items.map((row) => (
                  <tr key={row.ticket_id}>
                    <th scope="row">
                      #{row.ticket_id}
                      {row.order_id !== null && <> · sipariş #{row.order_id}</>}
                    </th>
                    <td className={styles.wrap}>{row.subject}</td>
                    <td>{statuses[row.status]}</td>
                    <td>{row.language ?? "—"}</td>
                    <td>{row.category ?? "—"}</td>
                    <td>{row.priority === null ? "—" : priorities[row.priority] ?? row.priority}</td>
                    <td className={styles.wrap}>
                      {row.status === "triaged" ? (
                        <>
                          <p>{row.summary}</p>
                          {row.suspicious_content && <p role="note">Talep AI&apos;ya talimat vermeye çalışıyor: kendin oku.</p>}
                          {row.warnings.map((warning) => <p key={warning} role="note">Kontrol et: {warning}</p>)}
                          <details>
                            <summary>Yanıt taslağı</summary>
                            <p className={styles.draft}>{row.draft_reply}</p>
                          </details>
                        </>
                      ) : row.status === "failed" ? (
                        <p>Sınıflandırılamadı ({row.error ?? "bilinmeyen hata"}). Elle ele al.</p>
                      ) : (
                        <p>Worker sınıflandıracak.</p>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {page.next_before_id != null && <Link href={`/tickets?${next}`}>Daha eski talepler</Link>}
        </>
      )}
    </main>
  );
}
