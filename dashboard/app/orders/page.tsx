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
  fulfil: "Ready to ship",
  await_payment: "Awaiting payment",
  payment_failed: "Payment failed",
  closed: "Closed",
  ignore: "Ignored",
  review: "Manual review",
};

const dateFormat = new Intl.DateTimeFormat("en-GB", {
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
      <Link href="/">Back to review queue</Link>
      <h1>Orders</h1>
      <p>See how the rules routed each order.</p>
      {page === null ? (
        <p role="alert">Could not load orders.</p>
      ) : page.items.length === 0 ? (
        <p>No orders yet.</p>
      ) : (
        <>
          <div className={styles.tableWrap} tabIndex={0} role="region" aria-label="Order list">
            <table className={styles.table}>
              <thead>
                <tr>
                  <th scope="col">Order</th>
                  <th scope="col">WooCommerce status</th>
                  <th scope="col">Routing</th>
                  <th scope="col">Manual review</th>
                  <th scope="col">Rule flags</th>
                  <th scope="col">Amount</th>
                  <th scope="col">Billing → shipping</th>
                  <th scope="col">Updated (UTC)</th>
                </tr>
              </thead>
              <tbody>
                {page.items.map((row) => (
                  <tr key={row.order_id}>
                    <th scope="row">#{row.order_id}</th>
                    <td>{row.status}</td>
                    <td>{row.route === null ? "Not processed" : routes[row.route] ?? row.route}</td>
                    <td>{row.needs_review ? "Required" : "Not required"}</td>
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
            <Link href={`/orders?before_id=${page.next_before_id}`}>Older orders</Link>
          )}
        </>
      )}
    </main>
  );
}
