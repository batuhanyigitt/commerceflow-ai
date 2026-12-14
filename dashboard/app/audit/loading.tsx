import styles from "../page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Audit history</h1>
      <p role="status">Loading audit records…</p>
    </main>
  );
}
