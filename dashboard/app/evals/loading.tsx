import styles from "../page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Evaluation results</h1>
      <p role="status">Loading evaluation reports…</p>
    </main>
  );
}
