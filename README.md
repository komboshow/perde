# Perde

YouTube linkini yapıştır, perde açılsın. İki sürümü var:

| | Web sitesi | Yerel sürüm |
|---|---|---|
| Nerede | [komboshow.github.io/perde](https://komboshow.github.io/perde/) | `yerel` klasörü |
| Kurulum | Yok | Windows, Python ve Node.js gerekir |
| Oynatıcı | YouTube'un oynatıcısı, kendi düğmelerimiz | Tamamen kendi oynatıcımız |
| Görüntü kalitesi | YouTube seçer | Sen seçersin, 144p'den 4K'ya |
| İnternetsiz izleme | Yok | Var, istersen videoyu bilgisayara indirirsin |

## Yerel sürümü kurmak

1. [Python](https://www.python.org/downloads/) ve [Node.js](https://nodejs.org/) kurulu olsun.
2. Bu sayfada **Code → Download ZIP** ile indir ve klasöre çıkar.
3. `yerel` klasöründeki `Perde.bat` dosyasına çift tıkla. İlk açılışta gerekli araçları (yaklaşık 42 MB) kendisi indirir.

Siyah pencere açık kaldığı sürece çalışır. Linki yapıştırınca video indirilmeden, doğrudan başlar. "Bilgisayara indir" dersen `yerel/Videolar` klasörüne kaydedilir. Videolar bir gün açılmazsa Perde'yi kapatıp `Guncelle.bat` dosyasını çalıştır.

Program yalnızca kendi bilgisayarından erişilir. Arka planda [yt-dlp](https://github.com/yt-dlp/yt-dlp) ve [ffmpeg](https://ffmpeg.org/) kullanır.

YouTube'un kuralları izinsiz indirmeyi yasaklar. Yalnızca kendi videoların ya da indirme hakkın olan videolar için kullan.
