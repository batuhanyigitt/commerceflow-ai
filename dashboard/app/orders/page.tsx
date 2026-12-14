import Link from "next/link";
import { apiGet } from "@/lib/api";
import styles from "../page.module.css";

type OrderPage = {
  items: {
    order_id: number;
    status: string;
    currency: string;
    total: string;
    billing_country: string | null;
    shipping_country: string | null;
    route: string | null;
    needs_review: boolean;
    flags: string[];
    modified_at: string;
  }[];
  next_before_id: number | null;
};

const routes: Record<string, string> = {
  fulfil: "Gönderime hazır",
  await_payment: "Ödeme bekleniyor",
  payment_failed: "Ödeme başarısız",
  closed: "Kapandı",
  ignore: "Yok sayıldı",
  review: "İnsan incelemesi",
};

const dateFormat = new Intl.DateTimeFormat("tr-TR", {
  dateStyle: "short",
  timeStyle: "short",
  timeZone: "UTC",
});

export default async function Orders({ searchParams }: PageProps<"/orders">) {
  const { before_id } = await searchParams;
  const query = new URLSearchParams({ limit: "25" });
  if (
    typeof before_id === "string" && /^[1-9]\d{0,18}$/.test(before_id)
    && BigInt(before_id) <= BigInt("9223372036854775807")
  ) {
    query.set("before_id", before_id);
  }

  const page = await apiGet<OrderPage>(`/api/orders?${query}`).catch(() => null);

  return (
    <main className={styles.main}>
      <Link href="/">İnceleme kuyruğuna dön</Link>
      <h1>Siparişler</h1>
      <p>Kuralların her siparişi nereye yönlendirdiği. Müşteri bilgisi bu listede gösterilmez.</p>
      {page === null ? (
        <p role="alert">Siparişler yüklenemedi.</p>
      ) : page.items.length === 0 ? (
        <p>Henüz sipariş yok.</p>
      ) : (
        <>
          <div className={styles.tableWrap} tabIndex={0} role="region" aria-label="Sipariş listesi">
            <table className={styles.table}>
              <thead>
                <tr>
                  <th scope="col">Sipariş</th>
                  <th scope="col">WooCommerce durumu</th>
                  <th scope="col">Yönlendirme</th>
                  <th scope="col">İnsan kararı</th>
                  <th scope="col">Kural bayrakları</th>
                  <th scope="col">Tutar</th>
                  <th scope="col">Fatura → teslimat</th>
                  <th scope="col">Güncellendi (UTC)</th>
                </tr>
              </thead>
              <tbody>
                {page.items.map((row) => (
                  <tr key={row.order_id}>
                    <th scope="row">#{row.order_id}</th>
                    <td>{row.status}</td>
                    <td>{row.route === null ? "İşlenmedi" : routes[row.route] ?? row.route}</td>
                    <td>{row.needs_review ? "Gerekli" : "Gerekmiyor"}</td>
                    <td>{row.flags.length === 0 ? "—" : row.flags.join(", ")}</td>
                    <td>{row.total} {row.currency}</td>
                    <td>{row.billing_country ?? "—"} → {row.shipping_country ?? "—"}</td>
                    <td><time dateTime={row.modified_at}>{dateFormat.format(new Date(row.modified_at))}</time></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {page.next_before_id !== null && (
            <Link href={`/orders?before_id=${page.next_before_id}`}>Daha eski siparişler</Link>
          )}
        </>
      )}
    </main>
  );
}
