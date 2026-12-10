import styles from "../page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Denetim geçmişi</h1>
      <p role="status">Denetim kayıtları yükleniyor…</p>
    </main>
  );
}
