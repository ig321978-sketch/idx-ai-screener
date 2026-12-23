# IDX AI Short-Term Momentum Screener

Pipeline momentum jangka pendek 1–5 hari bursa untuk saham Bursa Efek Indonesia (BEI/IDX): unduh OHLCV harian, hitung indikator secara mandiri, saring kandidat per kategori, ambil berita Google News, minta bacaan Gemini, lalu kirim ringkasan HTML ke Telegram. Pencatatan ke Supabase bersifat opsional.

Proyek ini hanya untuk analisis dan notifikasi. Tidak ada eksekusi order atau trading otomatis. Strategi bersifat anti-FOMO: jangan mengejar harga yang sudah jauh dari EMA5.

## Fitur

- Data harian Yahoo Finance lewat `yfinance` (`period=6mo`, `interval=1d`). Kode tanpa `.JK` otomatis ditambah suffix.
- Indikator ditulis tangan dengan pandas/numpy (tanpa `pandas-ta`): EMA 5, EMA 10, EMA 20, SMA 20, Parabolic SAR, RSI 14 Wilder, ATR 14 Wilder, volume MA 10 dan MA 20, nilai transaksi, close strength.
- Watchlist 115 nama dalam dua kategori: `liquid_bluechip` dan `midcap_aggressive`.
- Monitor posisi OPEN: alert jual intraday dari `portfolio.json`, dengan sinkron Supabase opsional ke tabel `active_positions`.
- Filter likuiditas: blue-chip minimal Rp20 miliar, midcap minimal Rp5 miliar nilai transaksi harian.
- Berita Google News RSS bahasa Indonesia untuk kandidat dan IHSG.
- Screener dua tingkat per kategori, maksimal 7 kandidat ke Gemini `gemini-4-neon`, dengan fallback `gemini-3.5-flash-lite` (SDK resmi `google-genai`).
- Laporan Telegram memakai rekomendasi **BUY ON CLOSE**, **BUY ON WEAKNESS**, **WAIT & SEE**, atau **HINDARI**.
- CLI `main.py`, bot Telegram `bot.py`, jadwal GitHub Actions, dan logger Supabase opsional.

## Model Gemini

Default primer adalah `gemini-4-neon`. Jika panggilan itu gagal dengan error API (404, 403, 429, atau `ClientError`/`APIError` dari `google-genai`), analis mencoba `gemini-3.5-flash-lite`. Variabel `GEMINI_MODEL` dan `GEMINI_FALLBACK_MODEL` bersifat opsional: nilai kosong atau hanya spasi tidak menimpa default. Laporan Telegram yang berhasil ditutup dengan baris model yang menjawab, misalnya `<i>Model: gemini-4-neon</i>`.

## Instalasi

Butuh Python 3.11 atau lebih baru.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Isi `.env` sesuai kebutuhan. Jangan commit file `.env`.

## Variabel lingkungan

| Variabel | Wajib? | Keterangan |
| --- | --- | --- |
| `GEMINI_API_KEY` | Untuk analisis AI | Jika kosong, dry-run tetap mencetak indikator dan berita, lalu memakai fallback deterministik. |
| `GEMINI_MODEL` | Opsional | Nama model Gemini primer. Jika kosong atau tidak di-set, dipakai `gemini-4-neon`. |
| `GEMINI_FALLBACK_MODEL` | Opsional | Model cadangan jika primer gagal. Jika kosong atau tidak di-set, dipakai `gemini-3.5-flash-lite`. |
| `TELEGRAM_TOKEN` | Untuk kirim notifikasi / bot | Token bot Telegram. |
| `TELEGRAM_CHAT_ID` | Untuk kirim notifikasi / bot | Chat yang diizinkan. Bot menolak chat lain. |
| `SUPABASE_URL` | Opsional | Jika kosong bersama `SUPABASE_KEY`, logger database dilewati. |
| `SUPABASE_KEY` | Opsional | Service role atau anon key sesuai kebijakan RLS Anda. |

Jalankan `schema.sql` di SQL editor Supabase sebelum mengaktifkan logger. Unique `(signal_date, ticker)` mencegah duplikat di sesi yang sama. Jika tabel lama sudah ada, skrip yang sama menambah kolom momentum baru. Skrip yang sama juga membuat tabel `active_positions` untuk sinkron portofolio. Jika `SUPABASE_URL` dan `SUPABASE_KEY` kosong, posisi hanya disimpan di `portfolio.json`.

## GitHub Secrets

Di repository: **Settings → Secrets and variables → Actions**, tambahkan:

- `GEMINI_API_KEY`
- `GEMINI_MODEL` (opsional; jika tidak di-set atau kosong, dipakai `gemini-4-neon`)
- `GEMINI_FALLBACK_MODEL` (opsional; jika tidak di-set atau kosong, dipakai `gemini-3.5-flash-lite`)
- `TELEGRAM_TOKEN`
- `TELEGRAM_CHAT_ID`
- `SUPABASE_URL` (boleh kosong)
- `SUPABASE_KEY` (boleh kosong)

Workflow `.github/workflows/idx_screener.yml` memakai Python 3.11, memasang `requirements.txt`, lalu menjalankan `python main.py`. Workflow `.github/workflows/list_gemini_models.yml` hanya `workflow_dispatch`: ia memanggil `client.models.list()` dan mencetak nama model yang mendukung `generateContent`, tanpa menampilkan kunci API. Workflow `.github/workflows/intraday_exit.yml` menjalankan `python main.py --monitor-exit`.

Jadwal (hari bursa Senin–Jumat):

- Laporan sore: target 15:25 WIB, sebelum pre-close. GitHub sering menunda jadwal, jadi workflow dipicu tujuh kali antara 11:37 dan 15:43 WIB. Run pertama menunggu sampai 15:25 WIB lalu mengirim laporan; run lain berhenti jika laporan hari itu sudah terkirim. Run yang tertunda sampai lewat 20:00 WIB tidak mengirim apa pun.
- Pemicu utama laporan sore adalah tugas terjadwal Claude pukul 15:20 WIB, yang menjalankan workflow dengan input `laporan_sore=true`. Input itu memakai antrean dan penanda yang sama dengan jadwal GitHub, jadi laporan tetap terkirim sekali per hari. Jadwal GitHub hanya cadangan.
- Run terjadwal memakai `python main.py --scheduled`: jika data harga terbaru bukan dari hari ini (misalnya bursa libur), yang terkirim hanya pemberitahuan singkat tanpa rekomendasi.
- `*/15 2-8 * * 1-5` UTC = setiap 15 menit, 09:00–15:00 WIB, monitor exit
- `workflow_dispatch` untuk jalan manual

Workflow monitor exit paling efektif jika Supabase aktif, supaya `/beli` dari bot Telegram tersinkron ke GitHub Actions. Runner GitHub Actions tidak menyimpan `portfolio.json` antar-jalan. Data yfinance tertunda sekitar 15 menit; cek bid-offer live sebelum menjual.

Pengiriman Telegram yang gagal membuat proses keluar dengan kode bukan nol. HTML keluar disanitasi: hanya tag yang aman untuk Telegram, dan karakter `<`, `>`, `&` pada judul berita atau teks dinamis di-escape. Pesan yang lebih dari 4000 karakter dipecah.

## Menjalankan CLI

Dari root repository:

```bash
# Pindai watchlist, berita, analisis AI, kirim Telegram, catat Supabase jika dikonfigurasi
python main.py

# Sama seperti di atas, tetapi hanya cetak ke terminal
python main.py --dry-run

# Satu saham, lewati filter screener
python main.py --ticker IMPC

# Satu saham + dry-run (indikator dan berita tetap dicetak meski GEMINI_API_KEY kosong)
python main.py --ticker IMPC --dry-run

# Monitor posisi OPEN; di luar jam bursa dilewati tanpa error
python main.py --monitor-exit

# Paksa monitor di luar jam bursa, cetak saja
python main.py --monitor-exit --force --dry-run
```

Laporan sore `python main.py` menampilkan ringkasan portofolio aktif di atas, sebelum kandidat beli baru. Logika screener beli 15:30 WIB tidak berubah.

Jika unduhan Yahoo gagal, fetcher mencoba ulang lalu mencatat error. Satu ticker yang gagal tidak menghentikan pemindaian watchlist. Kegagalan RSS mengembalikan daftar kosong dan tidak menghentikan pipeline.

`--ticker` dan `/analisa` tetap menganalisis nama yang tidak lolos filter otomatis, lalu menandai risiko `LOW_LIQUIDITY`, `OVEREXTENDED`, `WEAK_CLOSE`, dan `HIGH_UPPER_SHADOW` bila relevan. Pemindaian otomatis mengeluarkan nama yang gagal filter.

Jika tidak ada kandidat, pipeline tetap menyusun sentimen IHSG dan pernyataan bahwa tidak ada sinyal valid 1–5 hari hari ini.

Jika Gemini gagal, fallback deterministik tetap menghasilkan laporan yang bisa dipakai dari angka indikator dan judul berita yang sudah diambil.

## Bot Telegram

```bash
python bot.py
```

Perintah (hanya `TELEGRAM_CHAT_ID`):

- `/start` dan `/help` — termasuk ringkasan strategi 1–5 hari
- `/analisa <KODE>`
- `/scan`
- `/watchlist` — dikelompokkan per kategori
- `/add <KODE> [bluechip|midcap]` — default `midcap`; divalidasi dulu ke yfinance
- `/remove <KODE>`
- `/beli <KODE> <HARGA_BELI> [SL] [TP1]` — catat posisi OPEN; SL/TP default mengikuti kategori
- `/jual <KODE>` — tutup posisi
- `/sl <KODE> <HARGA_SL_BARU>` — ubah stop loss
- `/posisi` — daftar posisi OPEN

Bot juga menjalankan monitor exit setiap 300 detik lewat job-queue. Di luar jam bursa IDX job itu dilewati.

Pesan memakai `parse_mode=HTML`.

## Watchlist

`watchlist.json` berisi 115 kode tanpa suffix `.JK`: 37 `liquid_bluechip` dan 78 `midcap_aggressive`. Daftar lengkap ada di file itu.

Nama di luar watchlist diperlakukan sebagai `MIDCAP_AGGRESSIVE`.

## Definisi indikator

Semua dihitung di `src/indicators.py`.

- **EMA 5 / EMA 10 / EMA 20**: exponential moving average `span=N`, `adjust=False`.
- **SMA 20**: rata-rata sederhana harga penutupan 20 bar.
- **RSI 14 Wilder**: rata-rata gain/loss pertama adalah SMA dari 14 perubahan pertama; berikutnya `avg = (prev_avg * 13 + current) / 14`.
- **ATR 14 Wilder**: true range memakai close sebelumnya. ATR pertama adalah SMA dari 14 true range pertama; berikutnya smoothing Wilder. **atr_pct** = ATR / close × 100.
- **Parabolic SAR**: aturan Wilder/TradingView, AF awal 0.02, kenaikan 0.02, maksimum 0.20. Diinisialisasi dari dua bar pertama. `sar_bullish` benar jika SAR di bawah close. `sar_just_flipped` benar jika SAR berbalik bullish dalam 1–3 bar terakhir.
- **Volume MA 10** dan **vol_ratio_10** = volume hari ini / MA volume 10.
- **Volume MA 20** dan **vol_ratio_20** = volume hari ini / MA volume 20. Rasio ini yang dipakai screener.
- **tx_value_idr** = close × volume. **tx_value_bn** = nilai itu dalam miliar rupiah, dibulatkan 2 desimal.
- **dist_from_ema5_pct** = `(close - ema5) / ema5 × 100`.
- **close_strength** = `(close - low) / (high - low)`, atau 0 jika high = low. **close_strength_pct** = close_strength × 100.
- **high_5d / high_10d / low_5d**: high tertinggi 5/10 bar dan low terendah 5 bar, **termasuk** bar terbaru.
- **breakout_10d**: close di atas high tertinggi 10 bar **sebelum** bar terbaru.
- **ema20_bounce**: low menyentuh area EMA20 (maksimal 1% di atasnya), lalu close di atas EMA20 dan di atas open.
- **upper_shadow_ratio**: `(high - max(open, close)) / (high - low)`, atau 0 jika high = low.
- **category**: `BLUECHIP` atau `MIDCAP_AGGRESSIVE`.

### Status MA

Prioritas: `EMA_GOLDEN_CROSS`, lalu `MOMENTUM_ALIGNED`, lalu `BREAKOUT_MA`.

- **EMA_GOLDEN_CROSS**: EMA5 memotong ke atas EMA20 hari ini dan close di atas EMA20.
- **MOMENTUM_ALIGNED**: `close > ema5 > ema20`.
- **BREAKOUT_MA**: close di atas EMA5 dan EMA20, EMA5 masih di bawah EMA20 tetapi naik.
- **BEARISH**: `close < ema20` atau `ema5 < ema20`.
- **CONSOLIDATION**: sisanya, terutama pullback di antara EMA20 dan EMA5 saat tren naik.

## Aturan screener

Syarat bersama pemindaian otomatis: `sar_bullish`, `close > ema20`, `ema5 > ema20`, `50 <= rsi14 <= 70`, dan `close_strength >= 0.65`. Nama yang gagal syarat ini, atau di bawah ambang likuiditas, tidak masuk kandidat.

Tier 1 jika `vol_ratio_20 >= 1.5` **dan** ada pemicu entry (`breakout_10d` atau `ema20_bounce`). Selain itu Tier 2, dengan flag `NEEDS_VOLUME_CONFIRMATION` dan/atau `NO_ENTRY_TRIGGER`.

**liquid_bluechip** — `tx_value_idr >= 20_000_000_000`

- `1.0 <= pct_change <= 7.0`
- `dist_from_ema5_pct <= 5.0`

**midcap_aggressive** — `tx_value_idr >= 5_000_000_000`

- `1.5 <= pct_change <= 10.0`
- `dist_from_ema5_pct <= 7.0`

Flag risiko analisis manual: `LOW_LIQUIDITY` jika nilai transaksi di bawah ambang kategori; `OVEREXTENDED` jika jarak ke EMA5 melebihi batas kategori; `WEAK_CLOSE` jika `close_strength < 0.65`; `HIGH_UPPER_SHADOW` jika `upper_shadow_ratio >= 0.40`; `RSI_OUT_OF_RANGE` jika RSI di luar 50-70.

Skor komposit: +2.0 jika Tier 1, plus `min(vol_ratio_20, 3.0)`, plus `close_strength`, +1.0 jika SAR baru flip, +1.5 untuk `EMA_GOLDEN_CROSS`, +1.0 untuk `MOMENTUM_ALIGNED`, +0.7 untuk `BREAKOUT_MA`. Urutan: skor menurun, lalu Tier 1 di atas Tier 2 jika skor seri. Paling banyak 7 kandidat dikirim ke berita dan Gemini.

## Berita

Google News RSS bahasa Indonesia, User-Agent peramban, timeout 10 detik.

- Per ticker: `https://news.google.com/rss/search?q=saham+{TICKER}+when:5d&hl=id&gl=ID&ceid=ID:id` (3–5 judul)
- IHSG: `https://news.google.com/rss/search?q=IHSG+hari+ini+when:2d&hl=id&gl=ID&ceid=ID:id` (3 judul)

Yang diambil: `title`, `source`, `pubDate`. Berita hanya diambil untuk kandidat hasil saringan atau satu nama `--ticker` / `/analisa`.

## Laporan Telegram

Peran analis: Short-Term Momentum & BSJP, horizon 1–5 hari bursa, anti-FOMO.

1. Sentimen IHSG, 1–2 kalimat.
2. Setiap kandidat: nomor, ticker, `[BLUE-CHIP]` atau `[LAPIS 2 - AGRESIF]`, close, %, tier, rekomendasi `BUY ON CLOSE` / `BUY ON WEAKNESS` / `WAIT & SEE` / `HINDARI`.
3. Sentimen berita Positif / Netral / Negatif, atau kalimat persis: `Tidak ada katalis berita signifikan dalam 5 hari terakhir; pergerakan murni teknikal.`
4. Bacaan teknikal EMA5/EMA20, SAR, RSI, ATR, close strength, `vol_ratio_20`, pemicu entry, `tx_value_bn`.
5. Rencana trading: entry close 15:40–15:50 atau pullback ke EMA20; stop 1,5 ATR, diperketat ke 3% bluechip / 4% midcap jika lebih lebar, tetapi tidak lebih dekat dari 1 ATR; TP1 1,5 kali dan TP2 2,5 kali jarak stop; keluar di hari ke-5 jika belum bergerak.
6. Catatan risiko untuk volume tipis, close lemah, overextended, upper shadow panjang, `LOW_LIQUIDITY`. Midcap: ukuran posisi lebih kecil.
7. Berita negatif kuat (suspensi, rugi besar, gagal bayar, gugatan) menurunkan rekomendasi ke `WAIT & SEE` atau `HINDARI`.
8. Penutup: cek Bid-Offer dan Broker Summary di Stockbit sebelum 15:50 WIB.

Jika tidak ada kandidat, bot tetap mengirim ringkasan IHSG dan pernyataan bahwa tidak ada sinyal valid 1–5 hari hari ini.

## Struktur

## Monitor exit

Jam IDX (`Asia/Jakarta`): Senin–Kamis 09:05–12:00 dan 13:30–15:50; Jumat 09:05–11:30 dan 14:00–15:50. Akhir pekan atau di luar jam itu, monitor dilewati kecuali `--force`.

Untuk setiap posisi OPEN, monitor mengambil bar 5 menit (`period=5d`) dan indikator harian 3 bulan, lalu mengecek trigger berurutan: `HARD_STOP_LOSS`, `TRAILING_STOP_HIT`, `TP2_REACHED`, `TP1_REACHED`, `INTRADAY_EXHAUSTION`, `TIME_STOP`. Jika tidak ada trigger, Gemini dan Telegram tidak dipanggil. Alert memakai Gemini dengan fallback model yang sama seperti screener beli.

`TIME_STOP` aktif mulai 5 hari kerja setelah tanggal beli, sesudah 14:30 WIB, jika PnL masih +2% atau kurang (termasuk rugi yang belum kena stop).

Default `/beli` jika SL/TP tidak diisi: SL memakai aturan ATR yang sama dengan rencana trading; jika ATR tidak tersedia, −3% bluechip / −4% midcap. TP1 dan TP2 adalah 1,5 dan 2,5 kali jarak SL. Posisi lama di `portfolio.json` tidak diubah.

## Struktur

```
.github/workflows/idx_screener.yml
.github/workflows/intraday_exit.yml
.github/workflows/list_gemini_models.yml
src/
  config.py
  data_fetcher.py
  indicators.py
  screener.py
  swing_rules.py
  news_fetcher.py
  ai_analyst.py
  telegram_notifier.py
  db_logger.py
  portfolio_manager.py
  exit_monitor.py
bot.py
main.py
watchlist.json
portfolio.json
schema.sql
requirements.txt
.env.example
```

## Catatan risiko

Output adalah bacaan momentum jangka pendek dan sentimen, bukan rekomendasi investasi berizin. Keputusan akhir tetap perlu cek Bid-Offer dan Broker Summary di Stockbit, serta manajemen risiko pribadi.
