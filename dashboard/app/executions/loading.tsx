import styles from "../page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Çalıştırma geçmişi</h1>
      <p role="status">Çalıştırma geçmişi yükleniyor…</p>
    </main>
  );
}
