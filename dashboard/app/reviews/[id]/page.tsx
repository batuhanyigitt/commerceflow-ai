import Link from "next/link";
import { notFound } from "next/navigation";
import { apiGet, type ReviewSummary } from "@/lib/api";
import styles from "../../page.module.css";
import DecisionForm from "./decision-form";

type ReviewDetail = ReviewSummary & {
  flags: { code: string; detail?: string }[];
  ai_result: {
    suggested_action: string;
    risk_level: string;
    reasons: string[];
  } | null;
  decided_by: string | null;
  decision_reason: string | null;
  woo_note:
    | { state: "written"; note_id: number; written_at: string }
    | { state: "pending"; attempts: number; last_error: string | null }
    | { state: "failed"; error: string }
    | { state: "off" | "not_decided" };
  order: {
    status: string;
    currency: string;
    total: string;
    billing_country: string | null;
    shipping_country: string | null;
    customer: { name: string | null; email: string | null };
  };
};

function wooNoteText(note: ReviewDetail["woo_note"] | undefined): string | null {
  switch (note?.state) {
    case "written":
      return `WooCommerce note · Added to the order as a private note (note #${note.note_id}).`;
    case "pending":
      return note.last_error
        ? `WooCommerce note · Waiting to be written; the last attempt failed: ${note.last_error}`
        : "WooCommerce note · Waiting to be written.";
    case "failed":
      return `WooCommerce note · Could not be written: ${note.error} After fixing the cause, run: `
        + "python -m commerceflow.cli review-notes --retry-failed";
    case "off":
      return "WooCommerce note · Off; the decision is recorded in CommerceFlow only.";
    default:
      return null;
  }
}

export default async function ReviewDetailPage({ params }: PageProps<"/reviews/[id]">) {
  const { id } = await params;
  if (!/^[1-9]\d{0,18}$/.test(id) || BigInt(id) > BigInt("9223372036854775807")) notFound();

  const review = await apiGet<ReviewDetail>(`/api/reviews/${id}`).catch((error: unknown) => {
    if (error instanceof Error && error.message === "Dashboard API returned 404") notFound();
    return null;
  });

  if (review === null) {
    return (
      <main className={styles.main}>
        <Link href="/">Back to review queue</Link>
        <h1>Review #{id}</h1>
        <p role="alert">Could not load review details.</p>
      </main>
    );
  }

  const wooNote = wooNoteText(review.woo_note);

  return (
    <main className={styles.main}>
      <Link href="/">Back to review queue</Link>
      <h1>Review #{review.review_id}</h1>

      <section className={styles.section} aria-labelledby="order-heading">
        <h2 id="order-heading">Order #{review.order_id}</h2>
        <dl className={styles.facts}>
          <div><dt>Status</dt><dd>{review.order.status}</dd></div>
          <div><dt>Amount</dt><dd>{review.order.total} {review.order.currency}</dd></div>
          <div><dt>Billing country</dt><dd>{review.order.billing_country || "—"}</dd></div>
          <div><dt>Shipping country</dt><dd>{review.order.shipping_country || "—"}</dd></div>
          <div><dt>Customer</dt><dd>{review.order.customer.name || "—"}</dd></div>
          <div><dt>Email</dt><dd>{review.order.customer.email || "—"}</dd></div>
        </dl>
      </section>

      <section className={styles.section} aria-labelledby="risk-heading">
        <h2 id="risk-heading">Risk flags</h2>
        {review.flags.length ? (
          <ul className={styles.detailList}>
            {review.flags.map((flag, index) => (
              <li key={`${flag.code}-${index}`}>
                <strong>{flag.code}</strong>{flag.detail ? ` — ${flag.detail}` : ""}
              </li>
            ))}
          </ul>
        ) : <p>No risk flags.</p>}
      </section>

      <section className={styles.section} aria-labelledby="ai-heading">
        <h2 id="ai-heading">AI recommendation</h2>
        {review.ai_result ? (
          <>
            <p>{review.ai_result.suggested_action} · Risk: {review.ai_result.risk_level}</p>
            <ul className={styles.detailList}>
              {review.ai_result.reasons.map((reason, index) => <li key={index}>{reason}</li>)}
            </ul>
          </>
        ) : <p>No recommendation yet.</p>}
      </section>

      <section className={styles.section} aria-labelledby="decision-heading">
        <h2 id="decision-heading">Operator decision</h2>
        {review.status === "pending" ? <DecisionForm id={id} /> : (
          <>
            <p>{review.status === "approved" ? "Approved" : "Rejected"} · {review.decided_by ?? "—"}</p>
            <p>{review.decision_reason || "No reason was recorded."}</p>
            {wooNote && <p>{wooNote}</p>}
          </>
        )}
      </section>
    </main>
  );
}
