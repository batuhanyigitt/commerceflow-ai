import styles from "../page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Support tickets</h1>
      <p role="status">Loading support tickets…</p>
    </main>
  );
}
