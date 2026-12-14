import styles from "../page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Orders</h1>
      <p role="status">Loading orders…</p>
    </main>
  );
}
