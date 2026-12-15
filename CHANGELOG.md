# Değişiklik günlüğü

## 0.2.0 — Yayın adayı

### Operatörler için

- WooCommerce sipariş ekranında AI önerisini ve operatör kararını inceleyebilirsiniz.
- Not yazma etkinse kararınız siparişe özel not olarak eklenir. Panelde notun beklediğini, yazıldığını veya gönderilemediğini görebilirsiniz. Aynı işlem yeniden denendiğinde ikinci bir not oluşturulmaz.
- Reddedilen siparişler yalnızca WooCommerce durumları `pending` veya `processing` ise `on-hold` durumuna alınır. Bu işlem siparişi iptal etmez.
- Canlı destek sınıflandırma ve araç değerlendirmeleri hız sınırına takılan istekleri yeniden dener. Destek değerlendirmesi gecikme ve maliyeti de raporlar.

### Yükseltme ve geri alma

1. Önce ara ortamda mevcut veritabanı parolalarıyla `DATABASE_URL`, `COMMERCEFLOW_DB_PASSWORD` ve WooCommerce kurulumu için `WOO_DB_PASSWORD`, `WOO_DB_ROOT_PASSWORD` uyumunu doğrulayın. Mevcut veritabanlarının parolalarını yeniden üretmeyin.
2. Onaydan sonra koddan önce `0008_review_notes.sql` uygulayın. İki boş bırakılabilir sütun eklenir. Kısıt doğrulaması ve indeks oluşturma sırasında kilit süresini temsili veriyle ölçün. Yazma işlemleri beklemeye başlarsa geçişi durdurun.
3. Not yazma kapalıyken eklentiyi, API’yi, worker’ı ve paneli güncelleyin. `/health/ready` yanıtını kontrol edin. Tek bir deneme mağazasında `WOO_BASE_URL` (Compose için `COMPOSE_WOO_BASE_URL`), `WOO_NOTES_USER` ve `WOO_NOTES_PASSWORD` ayarlarını API ve worker için etkinleştirin.
4. İlk 30 dakika API hatalarını, kuyruk gecikmesini ve başarısız `woo_review_note` işlerini izleyin. Yanlış sipariş durumu, çift not veya hazırlık kontrolü hatasında yayılımı durdurun.
5. Geri alırken yeni not üretimini kapatın ve bekleyen işleri kaydedin. Önceki sürümün imajları ve uyumlu yapılandırması geri yüklendikten sonra `docker compose up -d --no-deps --no-build api worker dashboard` çalıştırın. Yeni sütunları ve indeksi koruyun. WooCommerce’e yazılan notlar ve durumlar otomatik geri alınmaz. Etkilenen siparişleri tek tek kontrol edin.
