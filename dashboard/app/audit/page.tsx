import Link from "next/link";
import { apiGet } from "@/lib/api";
import styles from "../page.module.css";

type AuditPage = {
  items: {
    id: number;
    entity_id: string;
    order_id: number | null;
    actor: string;
    action: "review.approved" | "review.rejected";
    ai_suggestion: string | null;
    ai_agreed: boolean | null;
    correlation_id: string | null;
    created_at: string;
  }[];
  next_before_id: number | null;
};

const dateFormat = new Intl.DateTimeFormat("en-GB", {
  dateStyle: "short",
  timeStyle: "short",
  timeZone: "UTC",
});

export default async function Audit({ searchParams }: PageProps<"/audit">) {
  const { before_id } = await searchParams;
  const query = new URLSearchParams({ limit: "25" });
  if (
    typeof before_id === "string" && /^[1-9]\d{0,18}$/.test(before_id)
    && BigInt(before_id) <= BigInt("9223372036854775807")
  ) {
    query.set("before_id", before_id);
  }

  const page = await apiGet<AuditPage>(`/api/audit?${query}`).catch(() => null);

  return (
    <main className={styles.main}>
      <Link href="/">Back to review queue</Link>
      <h1>Audit history</h1>
      {page === null ? (
        <p role="alert">Could not load audit history.</p>
      ) : page.items.length === 0 ? (
        <p>No audit records on this page.</p>
      ) : (
        <>
          <div className={styles.tableWrap} tabIndex={0} role="region" aria-label="Audit records">
            <table className={styles.table}>
              <thead>
                <tr>
                  <th scope="col">Review</th>
                  <th scope="col">Order</th>
                  <th scope="col">Decision</th>
                  <th scope="col">Operator</th>
                  <th scope="col">AI recommendation</th>
                  <th scope="col">AI agreement</th>
                  <th scope="col">Time (UTC)</th>
                  <th scope="col">Request ID</th>
                </tr>
              </thead>
              <tbody>
                {page.items.map((row) => (
                  <tr key={row.id}>
                    <th scope="row">
                      <Link href={`/reviews/${encodeURIComponent(row.entity_id)}`}>#{row.entity_id}</Link>
                    </th>
                    <td>{row.order_id === null ? "—" : `#${row.order_id}`}</td>
                    <td>{row.action === "review.approved" ? "Approved" : "Rejected"}</td>
                    <td>{row.actor}</td>
                    <td>{row.ai_suggestion ?? "—"}</td>
                    <td>{row.ai_agreed === null ? "Not comparable" : row.ai_agreed ? "Agreed" : "Disagreed"}</td>
                    <td><time dateTime={row.created_at}>{dateFormat.format(new Date(row.created_at))}</time></td>
                    <td>{row.correlation_id ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {page.next_before_id !== null && (
            <Link href={`/audit?before_id=${page.next_before_id}`}>Older records</Link>
          )}
        </>
      )}
    </main>
  );
}
