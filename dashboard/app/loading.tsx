import styles from "./page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Review queue</h1>
      <p role="status">Loading reviews…</p>
    </main>
  );
}
