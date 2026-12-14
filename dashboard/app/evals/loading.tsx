import styles from "../page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Eval sonuçları</h1>
      <p role="status">Eval raporları yükleniyor…</p>
    </main>
  );
}
