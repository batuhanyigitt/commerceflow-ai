import Link from "next/link";
import { apiGet, type ReviewPage, type ReviewStatus } from "@/lib/api";
import styles from "./page.module.css";

type ReviewStats = {
  decision_count: number;
  comparable_count: number;
  agreed_count: number;
  agreement_rate: number | null;
};

const percent = new Intl.NumberFormat("en-GB", { style: "percent", maximumFractionDigits: 1 });

const statuses: Record<ReviewStatus, string> = {
  pending: "Pending",
  approved: "Approved",
  rejected: "Rejected",
};

const aiStatuses: Record<string, string> = {
  not_requested: "Not requested",
  pending: "Pending",
  done: "Recommendation ready",
  failed: "Recommendation unavailable",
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
      <h1>Review queue</h1>
      <nav className={styles.links} aria-label="Dashboard navigation">
        <Link href="/orders">Orders</Link>
        <Link href="/tickets">Support tickets</Link>
        <Link href="/executions">Execution history</Link>
        <Link href="/evals">Evaluation results</Link>
        <Link href="/audit">Audit history</Link>
      </nav>
      <section className={styles.section} aria-labelledby="agreement-heading">
        <h2 id="agreement-heading">AI–operator agreement</h2>
        {stats === null ? (
          <p role="alert">Could not load the agreement summary.</p>
        ) : (
          <dl className={styles.facts}>
            <div><dt>Total decisions</dt><dd>{stats.decision_count}</dd></div>
            <div><dt>Comparable decisions</dt><dd>{stats.comparable_count}</dd></div>
            <div>
              <dt>Agreement rate</dt>
              <dd>
                {stats.agreement_rate === null
                  ? "No comparable decisions yet"
                  : `${percent.format(stats.agreement_rate)} (${stats.agreed_count}/${stats.comparable_count})`}
              </dd>
            </div>
          </dl>
        )}
      </section>
      <form className={styles.filters} action="/">
        <label htmlFor="status">Status</label>
        <select id="status" name="status" defaultValue={filter}>
          <option value="">All</option>
          {Object.entries(statuses).map(([value, label]) => (
            <option key={value} value={value}>{label}</option>
          ))}
        </select>
        <button type="submit">Filter</button>
      </form>

      {page === null ? (
        <p role="alert">Could not load reviews. Check the API connection and server settings.</p>
      ) : page.items.length === 0 ? (
        <p>No reviews match this filter.</p>
      ) : (
        <>
          <div className={styles.tableWrap} tabIndex={0} role="region" aria-label="Review list">
            <table className={styles.table}>
              <thead>
                <tr>
                  <th scope="col">Review</th>
                  <th scope="col">Order</th>
                  <th scope="col">Status</th>
                  <th scope="col">AI recommendation</th>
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
          {page.next_after_id != null && <Link href={`/?${next}`}>Next page</Link>}
        </>
      )}
    </main>
  );
}
