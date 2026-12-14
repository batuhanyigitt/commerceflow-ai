import styles from "../page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Siparişler</h1>
      <p role="status">Siparişler yükleniyor…</p>
    </main>
  );
}
