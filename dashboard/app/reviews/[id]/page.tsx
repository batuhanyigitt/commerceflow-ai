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
  order: {
    status: string;
    currency: string;
    total: string;
    billing_country: string | null;
    shipping_country: string | null;
    customer: { name: string | null; email: string | null };
  };
};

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
        <Link href="/">İnceleme kuyruğuna dön</Link>
        <h1>İnceleme #{id}</h1>
        <p role="alert">İnceleme bilgileri yüklenemedi.</p>
      </main>
    );
  }

  return (
    <main className={styles.main}>
      <Link href="/">İnceleme kuyruğuna dön</Link>
      <h1>İnceleme #{review.review_id}</h1>

      <section className={styles.section} aria-labelledby="order-heading">
        <h2 id="order-heading">Sipariş #{review.order_id}</h2>
        <dl className={styles.facts}>
          <div><dt>Durum</dt><dd>{review.order.status}</dd></div>
          <div><dt>Tutar</dt><dd>{review.order.total} {review.order.currency}</dd></div>
          <div><dt>Fatura ülkesi</dt><dd>{review.order.billing_country || "—"}</dd></div>
          <div><dt>Teslimat ülkesi</dt><dd>{review.order.shipping_country || "—"}</dd></div>
          <div><dt>Müşteri</dt><dd>{review.order.customer.name || "—"}</dd></div>
          <div><dt>E-posta</dt><dd>{review.order.customer.email || "—"}</dd></div>
        </dl>
      </section>

      <section className={styles.section} aria-labelledby="risk-heading">
        <h2 id="risk-heading">Risk bayrakları</h2>
        {review.flags.length ? (
          <ul className={styles.detailList}>
            {review.flags.map((flag, index) => (
              <li key={`${flag.code}-${index}`}>
                <strong>{flag.code}</strong>{flag.detail ? ` — ${flag.detail}` : ""}
              </li>
            ))}
          </ul>
        ) : <p>Risk bayrağı yok.</p>}
      </section>

      <section className={styles.section} aria-labelledby="ai-heading">
        <h2 id="ai-heading">AI önerisi</h2>
        {review.ai_result ? (
          <>
            <p>{review.ai_result.suggested_action} · Risk: {review.ai_result.risk_level}</p>
            <ul className={styles.detailList}>
              {review.ai_result.reasons.map((reason, index) => <li key={index}>{reason}</li>)}
            </ul>
          </>
        ) : <p>Henüz bir öneri yok.</p>}
      </section>

      <section className={styles.section} aria-labelledby="decision-heading">
        <h2 id="decision-heading">Operatör kararı</h2>
        {review.status === "pending" ? <DecisionForm id={id} /> : (
          <>
            <p>{review.status === "approved" ? "Onaylandı" : "Reddedildi"} · {review.decided_by ?? "—"}</p>
            <p>{review.decision_reason || "Gerekçe kaydedilmemiş."}</p>
          </>
        )}
      </section>
    </main>
  );
}
