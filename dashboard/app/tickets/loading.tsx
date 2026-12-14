import styles from "../page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>Destek talepleri</h1>
      <p role="status">Destek talepleri yükleniyor…</p>
    </main>
  );
}
