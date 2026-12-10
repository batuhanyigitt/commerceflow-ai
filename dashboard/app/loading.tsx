import styles from "./page.module.css";

export default function Loading() {
  return (
    <main className={styles.main}>
      <h1>İnceleme kuyruğu</h1>
      <p role="status">İncelemeler yükleniyor…</p>
    </main>
  );
}
