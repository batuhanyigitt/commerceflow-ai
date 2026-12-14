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
  new: "Awaiting triage",
  triaged: "Triaged",
  failed: "Triage failed",
};

const priorities: Record<string, string> = { low: "Low", normal: "Normal", high: "High" };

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
      <Link href="/">Back to review queue</Link>
      <h1>Support tickets</h1>
      <p>Review the AI draft, then copy and edit it in your support tool before sending.</p>
      <form className={styles.filters} action="/tickets">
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
        <p role="alert">Could not load support tickets.</p>
      ) : page.items.length === 0 ? (
        <p>No tickets match this filter.</p>
      ) : (
        <>
          <div className={styles.tableWrap} tabIndex={0} role="region" aria-label="Support tickets">
            <table className={styles.table}>
              <thead>
                <tr>
                  <th scope="col">Ticket</th>
                  <th scope="col">Subject</th>
                  <th scope="col">Status</th>
                  <th scope="col">Language</th>
                  <th scope="col">Category</th>
                  <th scope="col">Priority</th>
                  <th scope="col">Summary and draft</th>
                </tr>
              </thead>
              <tbody>
                {page.items.map((row) => (
                  <tr key={row.ticket_id}>
                    <th scope="row">
                      #{row.ticket_id}
                      {row.order_id !== null && <> · order #{row.order_id}</>}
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
                          {row.suspicious_content && <p role="note">This ticket may contain instructions aimed at the AI. Review the original message.</p>}
                          {row.warnings.map((warning) => <p key={warning} role="note">Check: {warning}</p>)}
                          <details>
                            <summary>Reply draft</summary>
                            <p className={styles.draft}>{row.draft_reply}</p>
                          </details>
                        </>
                      ) : row.status === "failed" ? (
                        <p>Triage failed ({row.error ?? "unknown error"}). Review manually.</p>
                      ) : (
                        <p>Waiting for the worker to triage this ticket.</p>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {page.next_before_id != null && <Link href={`/tickets?${next}`}>Older tickets</Link>}
        </>
      )}
    </main>
  );
}
