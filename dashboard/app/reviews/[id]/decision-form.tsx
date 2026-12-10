"use client";

import { useActionState } from "react";
import styles from "../../page.module.css";
import { saveReviewDecision } from "./actions";

export default function DecisionForm({ id }: { id: string }) {
  const [state, submit, pending] = useActionState(saveReviewDecision.bind(null, id), { error: null });

  return (
    <form action={submit} className={styles.decisionForm}>
      <label htmlFor="decision-reason">Karar gerekçesi</label>
      <textarea id="decision-reason" name="reason" required minLength={5} maxLength={1000} rows={4} />
      <div className={styles.filters}>
        <button type="submit" name="decision" value="approve" disabled={pending}>Onayla</button>
        <button type="submit" name="decision" value="reject" disabled={pending}>Reddet</button>
      </div>
      {pending && <p role="status">Karar kaydediliyor…</p>}
      {state.error && <p role="alert">{state.error}</p>}
    </form>
  );
}
