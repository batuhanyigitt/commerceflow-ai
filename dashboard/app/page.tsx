import Link from "next/link";
import { apiGet, type ReviewPage, type ReviewStatus } from "@/lib/api";
import styles from "./page.module.css";

type ReviewStats = {
  decision_count: number;
  comparable_count: number;
  agreed_count: number;
  agreement_rate: number | null;
};

const percent = new Intl.NumberFormat("tr-TR", { style: "percent", maximumFractionDigits: 1 });

const statuses: Record<ReviewStatus, string> = {
  pending: "Bekliyor",
  approved: "Onaylandı",
  rejected: "Reddedildi",
};

const aiStatuses: Record<string, string> = {
  not_requested: "İstenmedi",
  pending: "Bekliyor",
  done: "Öneri hazır",
  failed: "Öneri alınamadı",
};

export default async function Home({ searchParams }: PageProps<"/">) {
  const { status, after_id } = await searchParams;
  const filter = status === "pending" || status === "approved" || status === "rejected" ? status : "";
  const cursor = typeof after_id === "string" && /^\d{1,19}$/.test(after_id) ? after_id : "";
  const query = new URLSearchParams({ limit: "25" });
  if (filter) query.set("status", filter);
  if (cursor) query.set("after_id", cursor);

  const [page, stats] = await Promise.all([
    apiGet<ReviewPage>(`/api/reviews?${query}`).catch(() => null),
    apiGet<ReviewStats>("/api/stats").catch(() => null),
  ]);
  const next = new URLSearchParams(query);
  next.delete("limit");
  if (page?.next_after_id != null) next.set("after_id", String(page.next_after_id));

  return (
    <main className={styles.main}>
      <h1>İnceleme kuyruğu</h1>
      <nav className={styles.links} aria-label="Panel sayfaları">
        <Link href="/orders">Siparişler</Link>
        <Link href="/tickets">Destek talepleri</Link>
        <Link href="/executions">Çalıştırma geçmişi</Link>
        <Link href="/evals">Eval sonuçları</Link>
        <Link href="/audit">Denetim geçmişi</Link>
      </nav>
      <section className={styles.section} aria-labelledby="agreement-heading">
        <h2 id="agreement-heading">AI–operatör uyumu</h2>
        {stats === null ? (
          <p role="alert">Uyum özeti yüklenemedi.</p>
        ) : (
          <dl className={styles.facts}>
            <div><dt>Toplam karar</dt><dd>{stats.decision_count}</dd></div>
            <div><dt>Karşılaştırılabilir karar</dt><dd>{stats.comparable_count}</dd></div>
            <div>
              <dt>Uyum oranı</dt>
              <dd>
                {stats.agreement_rate === null
                  ? "Henüz karşılaştırılabilir karar yok"
                  : `${percent.format(stats.agreement_rate)} (${stats.agreed_count}/${stats.comparable_count})`}
              </dd>
            </div>
          </dl>
        )}
      </section>
      <form className={styles.filters} action="/">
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
        <p role="alert">İncelemeler yüklenemedi. API bağlantısını ve sunucu ayarlarını kontrol et.</p>
      ) : page.items.length === 0 ? (
        <p>Bu filtreyle eşleşen inceleme yok.</p>
      ) : (
        <>
          <div className={styles.tableWrap} tabIndex={0} role="region" aria-label="İnceleme listesi">
            <table className={styles.table}>
              <thead>
                <tr>
                  <th scope="col">İnceleme</th>
                  <th scope="col">Sipariş</th>
                  <th scope="col">Durum</th>
                  <th scope="col">AI önerisi</th>
                </tr>
              </thead>
              <tbody>
                {page.items.map((row) => (
                  <tr key={row.review_id}>
                    <th scope="row"><Link href={`/reviews/${row.review_id}`}>#{row.review_id}</Link></th>
                    <td>#{row.order_id}</td>
                    <td>{statuses[row.status]}</td>
                    <td>{aiStatuses[row.ai_status] ?? row.ai_status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {page.next_after_id != null && <Link href={`/?${next}`}>Sonraki sayfa</Link>}
        </>
      )}
    </main>
  );
}
