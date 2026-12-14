import styles from "../page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Execution history</h1>
      <p role="status">Loading execution history…</p>
    </main>
  );
}
