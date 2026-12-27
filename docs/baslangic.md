# Başlangıç

Kendi fonksiyonların, kontrollerin ve kancaların (hook) ile şirketinin Jay'i üzerinde ajan
kur: ajan Jay'de, şirketin kendi verisi üzerinde ve şirket yetkilisinin koyduğu kurallarla
düşünür; fonksiyonların ise kendi makinelerinde çalışır. Aynı paketle, bir çalışma arkadaşın
sohbette soru sorduğunda Jay'in çağırdığı araçlar, şirketin verisini okuyan ve soru soran
programlar, çalışmalarını bildiren otomasyonlar yazarsın.

Jay, Jidai Labs'in şirketler için yaptığı bir yapay zeka ajanıdır. Bu paket programlarını
şirketinin Jay'ine bağlar: bir Jay olmadan hiçbir şey yapmaz.

Bu sayfa, programının ne zaman başladığını ve nasıl bittiğini Jay'e bildirmesiyle başlar.
Programını Jay'de durdurursan, bir sonraki başlangıçta işini yapmaz. Programın şirketin
onayladığı bir sorguyla Jay üzerinden veri de okuyabilir ([Veri okuma](#veri-okuma)).

Python dışındaki diller için: [HTTP çağrıları](http.md) (İngilizce).

## Erişim

Kod ücretsizdir. Bağlandığı Jay'i kullanmak için ise şirketin Jidai Labs'ten lisans alması ve
Jay'deki şirket yetkilisinin onay vermesi gerekir. Ardından
geliştirici kendi dizüstünde oturum açar (`jay login`), sunucu tek kullanımlık bir kodla
eşlenir; yalnızca çalışmalarını bildiren bir programa ise Jay'de oluşturulan bir rapor anahtarı
yeter. Şirketinde henüz Jay yoksa: [labsjidai.com](https://labsjidai.com).

## Verilerin

- Paket, Jay ile (`https://api.labsjidai.com`, ya da `JAY_BASE_URL` ile verdiğin adres) ve
  oturum açarken Jay'in gösterdiği oturum
  açma sunucusuyla konuşur. Başka hiçbir yere bir şey göndermez.
- Jay'e neyin gittiği ve neyi göremediği [How it behaves](behaviour.md#what-jay-sees) sayfasında
  (İngilizce) tek tek yazılıdır.
- Bir aracın döndürdüğü ve bir ajanın okuduğu veri, cevabı veren modele, yani şirketin Jay'de
  seçtiği model sağlayıcısına gider.
- Paket, bilgisayarında eşlemenin anahtarını ve Jay'e gönderilmeyi bekleyen bildirimleri yalnız
  senin kullanıcının okuyabildiği tek bir klasörde tutar (Windows'ta bu klasörü profil klasörün
  korur). Bunun dışında `jay dev` izlediği dosyaların yollarını geçici bir dosyaya yazar ve
  kapanırken siler; kaydettiğin rapor da gösterdiğin yerde durur.

## 1. Programını Jay'e ekle

Jay'de programını ekle ve onun için bir rapor anahtarı oluştur. Bir anahtar tek bir program
ve tek bir ortam (canlı ya da deneme) içindir. İlk denemeni deneme anahtarıyla yap.

Programın adı `<proje>__<program>` biçimindedir; arada iki alt çizgi var.

## 2. Paketi kur

Python 3.10 ya da daha yenisi gerekir:

```sh
pip install jay-sdk
```

## 3. Anahtarı ver

```sh
export JAY_REPORT_KEY='...'   # anahtar
```

Paket Jay'in adresini (`https://api.labsjidai.com`) kendisi bilir; başka bir adresi `JAY_BASE_URL`
ile verirsin. PowerShell'de `$env:JAY_REPORT_KEY = '...'` yazarsın. Anahtarı kodun içine yazma, depoya
koyma. Sürekli çalışan bir programda anahtarı kullandığın gizli bilgi kasasından al.

## 4. İşini `track` içine al

```python
import sys

from jay_sdk import Jay, Stopped


def main(jay: Jay) -> None:
    with jay.track("finance__night-invoices") as run:  # kendi programının adı
        print("working")  # kendi işin
        run.note("done")


if __name__ == "__main__":
    try:
        main(Jay())
    except Stopped:
        sys.exit(0)  # Jay durmanı istedi: iş yapılmadı
```

Bloğa girerken başlangıç, çıkarken bitiş bildirilir. Blok bir hatayla biterse çalışma
başarısız sayılır ve hata olduğu gibi devam eder. Yalnızca bloğun içindeki iş izlenir ve
durdurulabilir.

`note` insanların okuyacağı kısa bir nottur. İçine müşteri verisi ya da hata metni koyma.

## 5. Çalıştır ve Jay'de gör

Programı bir kez çalıştır, sonra Jay'de programına bak: ilk çalışmasını orada görürsün.

Görünmüyorsa programın çıktısındaki `jay:` ile başlayan uyarıyı oku. Uyarıda bir kod yazar:

| Kod | Ne yapmalı |
| --- | --- |
| `unauthenticated` | `JAY_REPORT_KEY` doğru mu, bak. |
| `key_revoked`, `key_expired` | Jay'de yeni bir anahtar oluştur. |
| `program_unknown` | `track` içindeki ad, anahtarın programıyla aynı olmalı. |
| `sdk_off` | Şirketin kendi programları Jay'de kapalı. |
| `no_answer` | Ağ bağlantını, verdiysen `JAY_BASE_URL` adresini kontrol et. |

İlk denemelerinde `Jay(strict=True)` kullanırsan Jay'in reddettiği bir bildirim hata olarak görünür.

## Jay'e ulaşılamazsa

Programın durmaz, işini yapar. Gönderilemeyen bildirimler diskte bekler ve sonraki bir
çalışmada gönderilir. Jay en son "dur" dediyse, ona ulaşılamazken de program çalışmaz.
Ayrıntılar: [How it behaves](behaviour.md) (İngilizce).

## Makineni eşle

Veri okumak, araç sunmak ve ajan çalıştırmak için rapor anahtarı değil, eşlenmiş bir makine
gerekir. Paketi `cli` ekiyle kur (sunucuda da):

```sh
pip install "jay-sdk[cli]"
```

### Dizüstünde

Önce Jay'de bir projeye eklenmiş olman gerekir. Sonra:

```sh
jay login
```

Tarayıcı açılır; beş dakika içinde Jay hesabınla oturum aç. Komut, eşlemenin hangi e-postayla
yapıldığını ve projelerini yazar: e-posta seninki mi, bak. Eşleme deneme ortamı içindir ve 30 gün
sürer; bitince `jay login` komutunu yeniden çalıştır.

Şirket dışından davet edildiysen davet edildiğin adresle oturum aç. Projeye, o şirketin yetkilisi
onay verince katılırsın; komut onayın beklendiğini söylerse sonra yeniden çalıştır.

### Sunucuda

1. Dizüstünde bir kod al. `billing` yerine projenin kısa adını yaz:

   ```sh
   jay machine code --project billing --run
   ```

   Bir sunucu iki işten biri için eşlenir. `--run` ile veri okur, soru sorar ve ajanlara görev
   verir. `--run` olmadan fonksiyonlarını (araç ve ajan) sunar, hiçbir şey okumaz.

   `--live` eklemezsen sunucu deneme (`test`) sunucusudur ve her zaman uydurma satır alır: kimsenin
   yerine geçmez. Canlı (`--live`) sunucu şirketin verisini alır; veri okuyacaksa kodu
   `--run --live` ile al. Dizüstü, sahibinin görebildiğini
   alır; göremiyorsa uydurma satır alır.

   Kod bir kez kullanılır ve on dakika geçerlidir.

2. Sunucuda, programını çalıştıran kullanıcıyla (`JAY_STATE_DIR` ayarladıysan aynı değerle)
   `jay machine enroll` çalıştır ve sorulunca kodu yaz. Komut bir parmak izi gösterir.

3. Parmak izinin Jay'e yazılmasını sağla: "Şirketin araçları" altında projenin sayfasında,
   "Onay bekliyor" görünen sunucuda "Sunucunun ekranındaki dört grup" alanına yazılır. Canlı
   sunucuda bunu yalnız şirket yetkilisi yapar; deneme sunucusunda şirketten, o kodu alabilecek
   biri de yapabilir. Dış bir firmadansan parmak izini şirkete gönder, onlardan biri yazsın;
   gizli bir bilgi değil. Yazılana kadar sunucu çalışmaz. Üç yanlış denemede sunucu kapatılır.

Sunucunun eşlemesi bir yıl sürer; 90 gün boyunca hiç bağlanmazsa kapanır.

### Kontrol et

Dizüstünde ya da sunucuda:

```sh
jay doctor
```

Yanlış olan ilk şeyi ve ne yapman gerektiğini söyler. Bir komut reddedilirse:
[When a call is refused](pairing.md#when-a-call-is-refused) (İngilizce).

## Veri okuma

Makineni eşledikten sonra (`open_orders` ve `due_before` yerine kendi sorgunun anahtarını ve
parametresini yaz):

```python
from jay_sdk import Jay

jay = Jay()
for query in jay.queries():
    print(query.key, query.name["tr"], [param["name"] for param in query.params])
    print(" ", query.description)

orders = jay.query("open_orders", due_before="2026-12-31")  # yukarıda yazılan anahtarlardan biri
for row in orders.rows():
    print(row)
```

Şirket yetkilisi projeye okumayı açana kadar liste boştur. `jay doctor` her projenin neyi
okuduğunu söyler.

- Tutarlar `Decimal`, tarihler `date` olarak gelir. `float` değer gönderilemez.
- Sonuç tam değilse `rows()` `NotWhole` hatası verir. Eksik listeyle devam etmek istiyorsan
  `rows(part=True)` yaz.
- `orders.sample` doğruysa satırlar uydurma örnektir, şirketin verisi değildir.
- SOAP ile okunan bir kaynakta boş hücre `None` ya da boş metin olarak gelir; hangisi olduğu
  bilinemez.
- Satırları günlüğe yazma.

## Her sabah

`--run --live` ile eşlenmiş bir sunucu, yalnız kendi kullanıcısının okuyabildiği bir `jay.env`
dosyası (mode 600) ve `jay machine enroll` çalıştıran kullanıcının crontab'ında tek satır:

```sh
JAY_REPORT_KEY=...                # yalnız program çalışmalarını bildiriyorsa
JAY_STATE_DIR=/srv/late/state     # eşlerken kullandığın; ayarlamadıysan satırı yazma
TZ=Europe/Istanbul                # kimin "dün"ü: `date.today()` makinenin günüdür
```

```cron
0 7 * * * cd /srv/late && set -a && . ./jay.env && set +a && .venv/bin/python main.py >>late.log 2>&1
```

- Cron satırındaki saat makinenin saatidir; `TZ` program içindir.
- Dosya adına günü koy, `Path(f"late-{day}.csv")`; eski dosya bugününki sanılmaz.
- Hata olursa program 1 ile biter. Şirket programlarını durdurduysa program `Stopped` alır ve
  senin yazdığın gibi biter; [örnek](../examples/late_orders/main.py) 0 ile biter, dosya yazmaz.
- Sunucunun eşlemesi bir yıl sürer, 90 gün hiç bağlanmazsa kapanır. Son gününü aynı ayarlarla
  çalıştırdığın `jay doctor` söyler.

## Araç: Jay senin fonksiyonunu çağırsın

Kendi fonksiyonunu Jay'e araç olarak sunabilirsin: `@tool` ile işaretle ve
`Jay().serve(tools=[...])` yaz. Fonksiyon senin makinende çalışır, yalnız okur ve şirket
yetkilisi onaylamadan çağrılmaz. Okumadaki gibi eşlenmiş bir makine gerekir. Çalışan örnek ve
kurallar: [Tools](tools.md).

## Ajan: işi Jay yürütsün

Ajan bir tanımdır: ne için olduğu, neyi kullanabileceği ve sonucunun biçimi. Düşünmeyi Jay
yapar; fonksiyonların ve kontrollerin senin makinende çalışır. `Jay().serve(agents=[...])` ile
sunulur; yeni ya da değişmiş bir ajan şirket yetkilisinin onayını bekler. Tanımlamak, görev
vermek ve Jay olmadan denemek: [Agents](agents.md) (İngilizce).
