# IDX AI Stock Screener, News & Analyst Pipeline

Pipeline analisis saham Bursa Efek Indonesia (BEI/IDX): unduh OHLCV harian, hitung indikator teknikal secara mandiri, saring kandidat per kategori, ambil berita Google News, minta bacaan Gemini, lalu kirim ringkasan HTML ke Telegram. Pencatatan ke Supabase bersifat opsional.

Proyek ini hanya untuk analisis dan notifikasi. Tidak ada eksekusi order atau trading otomatis.

## Fitur

- Data harian Yahoo Finance lewat `yfinance` (`period=6mo`, `interval=1d`). Kode tanpa `.JK` otomatis ditambah suffix.
- Indikator ditulis tangan dengan pandas/numpy (tanpa `pandas-ta`): SMA 10, SMA 20, RSI 14 Wilder, Parabolic SAR, volume MA 20, nilai transaksi.
- Watchlist 30 nama dalam dua kategori: `liquid_bluechip` dan `midcap_aggressive`.
- Filter likuiditas: blue-chip minimal Rp20 miliar, midcap minimal Rp5 miliar nilai transaksi harian.
- Berita Google News RSS bahasa Indonesia untuk kandidat dan IHSG.
- Screener dua tingkat per kategori, maksimal 7 kandidat ke Gemini `gemini-3.5-flash-lite` (SDK resmi `google-genai`).
- Laporan Telegram memakai rekomendasi **BUY ON CLOSE**, **BUY ON WEAKNESS**, **WAIT & SEE**, atau **HINDARI**.
- CLI `main.py`, bot Telegram `bot.py`, jadwal GitHub Actions, dan logger Supabase opsional.

## Model Gemini

Spesifikasi awal menyebut `gemini-2.5-flash`. Kunci API pengguna ini sudah mengembalikan **404** karena model itu tidak lagi tersedia untuk pengguna baru. Produksi tetap memakai `GEMINI_MODEL = gemini-3.5-flash-lite`, yang sudah berjalan.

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
| `GEMINI_API_KEY` | Untuk analisis AI | Jika kosong, dry-run tetap mencetak indikator dan berita, lalu melewati Gemini. |
| `TELEGRAM_TOKEN` | Untuk kirim notifikasi / bot | Token bot Telegram. |
| `TELEGRAM_CHAT_ID` | Untuk kirim notifikasi / bot | Chat yang diizinkan. Bot menolak chat lain. |
| `SUPABASE_URL` | Opsional | Jika kosong bersama `SUPABASE_KEY`, logger database dilewati. |
| `SUPABASE_KEY` | Opsional | Service role atau anon key sesuai kebijakan RLS Anda. |

Jalankan `schema.sql` di SQL editor Supabase sebelum mengaktifkan logger. Unique `(signal_date, ticker)` mencegah duplikat di sesi yang sama. Jika tabel lama sudah ada, skrip yang sama menambah kolom `category`, `tx_value_bn`, dan `ai_recommendation`.

## GitHub Secrets

Di repository: **Settings → Secrets and variables → Actions**, tambahkan:

- `GEMINI_API_KEY`
- `TELEGRAM_TOKEN`
- `TELEGRAM_CHAT_ID`
- `SUPABASE_URL` (boleh kosong)
- `SUPABASE_KEY` (boleh kosong)

Workflow `.github/workflows/idx_screener.yml` memakai Python 3.11, memasang `requirements.txt`, lalu menjalankan `python main.py`.

Jadwal (hari bursa Senin–Jumat):

- `25 8 * * 1-5` = 15:25 WIB, laporan sekitar 15:30 WIB sebelum pre-close
- `workflow_dispatch` untuk jalan manual

Pengiriman Telegram yang gagal membuat proses keluar dengan kode bukan nol. HTML keluar disanitasi: hanya tag yang aman untuk Telegram, dan karakter `<`, `>`, `&` pada judul berita atau teks dinamis di-escape.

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
```

Jika unduhan Yahoo gagal, fetcher mencoba ulang lalu mencatat error. Satu ticker yang gagal tidak menghentikan pemindaian watchlist. Kegagalan RSS mengembalikan daftar kosong dan tidak menghentikan pipeline.

`--ticker` dan `/analisa` tetap menganalisis nama yang nilainya di bawah ambang likuiditas, lalu menandai `LOW_LIQUIDITY`. Pemindaian otomatis mengeluarkan nama tersebut.

## Bot Telegram

```bash
python bot.py
```

Perintah (hanya `TELEGRAM_CHAT_ID`):

- `/start` dan `/help`
- `/analisa <KODE>`
- `/scan`
- `/watchlist` — dikelompokkan per kategori
- `/add <KODE> [bluechip|midcap]` — default `midcap`; divalidasi dulu ke yfinance
- `/remove <KODE>`

Pesan memakai `parse_mode=HTML`.

## Watchlist

`watchlist.json` berisi 30 kode tanpa suffix `.JK`.

**liquid_bluechip** (15): BBCA, BBRI, BMRI, BBNI, TLKM, ASII, UNTR, ICBP, KLBF, AMMN, BREN, ANTM, INCO, PTBA, PGAS.

**midcap_aggressive** (15): IMPC, BRMS, MEDC, ENRG, ESSA, RAJA, PTRO, CUAN, PGEO, MBMA, NCKL, MAPI, SSIA, CTRA, AUTO.

Nama di luar watchlist diperlakukan sebagai `MIDCAP_AGGRESSIVE`.

## Definisi indikator

Semua dihitung di `src/indicators.py`.

- **SMA 10 / SMA 20**: rata-rata sederhana harga penutupan.
- **RSI 14 Wilder**: rata-rata gain/loss pertama adalah SMA dari 14 perubahan pertama; berikutnya `avg = (prev_avg * 13 + current) / 14`.
- **Parabolic SAR**: aturan Wilder/TradingView, AF awal 0.02, kenaikan 0.02, maksimum 0.20. Diinisialisasi dari dua bar pertama. `sar_bullish` benar jika SAR di bawah close. `sar_just_flipped` benar jika SAR berbalik bullish dalam 1–3 bar terakhir.
- **Volume MA 20** dan **vol_ratio** = volume hari ini / MA volume 20.
- **tx_value_idr** = close × volume. **tx_value_bn** = nilai itu dalam miliar rupiah, dibulatkan 2 desimal.
- **high_20d / low_20d**: high tertinggi dan low terendah dari 20 bar terakhir **termasuk** bar terbaru (resistansi/support terdekat).
- **upper_shadow_ratio**: `(high - max(open, close)) / (high - low)`, atau 0 jika high = low. Nilai tinggi memperingatkan potensi false breakout.
- **category**: `BLUECHIP` atau `MIDCAP_AGGRESSIVE`.

### Status MA

Prioritas: `GOLDEN_CROSS`, lalu `BULLISH_ALIGNED`, lalu `BREAKOUT_MA`.

- **GOLDEN_CROSS**: MA10 memotong ke atas MA20 hari ini (`ma10_prev <= ma20_prev` dan `ma10 > ma20`).
- **BULLISH_ALIGNED**: `close > ma10 > ma20`.
- **BREAKOUT_MA**: `close > ma10` dan `close > ma20`, `ma10 < ma20`, dan MA10 sedang naik (`ma10 > ma10_prev`) sehingga mendekati MA20 dari bawah.
- **BEARISH**: `close < ma20`, atau `ma10 < ma20` dengan struktur lemah.
- **CONSOLIDATION**: kasus campuran lainnya.

## Aturan screener

Kedua kategori mensyaratkan `sar_bullish`, `close > ma10`, dan `close > ma20`. Nama di bawah ambang likuiditas tidak masuk pemindaian otomatis.

**liquid_bluechip** — `tx_value_idr >= 20_000_000_000`

- Tier 1: `45 <= rsi14 <= 68` dan `vol_ratio >= 1.2`
- Tier 2: `45 <= rsi14 <= 70` dan `vol_ratio < 1.2` → flag `NEEDS_VOLUME_CONFIRMATION`

**midcap_aggressive** — `tx_value_idr >= 5_000_000_000`

- Tier 1: `45 <= rsi14 <= 72` dan `vol_ratio >= 1.5`
- Tier 2: `45 <= rsi14 <= 75` dan `vol_ratio < 1.5` → flag `NEEDS_VOLUME_CONFIRMATION`

Skor komposit: +2.0 jika Tier 1, plus `min(vol_ratio, 3.0)`, +1.0 jika SAR baru flip, +1.5 untuk `GOLDEN_CROSS`, +1.0 untuk `BULLISH_ALIGNED`, +0.7 untuk `BREAKOUT_MA`. Urutan: skor menurun, lalu Tier 1 di atas Tier 2 jika skor seri. Paling banyak 7 kandidat dikirim ke berita dan Gemini.

## Berita

Google News RSS bahasa Indonesia, User-Agent peramban, timeout 10 detik.

- Per ticker: `https://news.google.com/rss/search?q=saham+{TICKER}+when:5d&hl=id&gl=ID&ceid=ID:id` (3–5 judul)
- IHSG: `https://news.google.com/rss/search?q=IHSG+hari+ini+when:2d&hl=id&gl=ID&ceid=ID:id` (3 judul)

Yang diambil: `title`, `source`, `pubDate`. Berita hanya diambil untuk kandidat hasil saringan atau satu nama `--ticker` / `/analisa`.

## Laporan Telegram

1. Sentimen IHSG, 1–2 kalimat.
2. Setiap kandidat: nomor, ticker, `[BLUE-CHIP]` atau `[LAPIS 2 - AGRESIF]`, close, %, tier, rekomendasi `BUY ON CLOSE` / `BUY ON WEAKNESS` / `WAIT & SEE` / `HINDARI`.
3. Sentimen berita Positif / Netral / Negatif, atau kalimat fallback jika tidak ada berita.
4. Bacaan teknikal termasuk `vol_ratio` dan `tx_value_bn`.
5. Rencana trading: entry, TP1/TP2, stop dari SAR atau MA20, R:R.
6. Catatan risiko untuk volume tipis, upper shadow panjang, `LOW_LIQUIDITY`. Midcap: ukuran posisi lebih kecil.
7. Berita negatif kuat (suspensi, rugi besar, gagal bayar, gugatan) menurunkan rekomendasi ke `WAIT & SEE` atau `HINDARI`.
8. Penutup: cek Bid-Offer dan Broker Summary di Stockbit sebelum 15:50 WIB pre-close.

Jika tidak ada kandidat, bot tetap mengirim ringkasan IHSG dan pernyataan bahwa tidak ada sinyal valid hari ini.

Jika Gemini dilewati, fallback memakai angka indikator dan judul berita yang sudah diambil. Harga tidak dikarang.

## Struktur

```
.github/workflows/idx_screener.yml
src/
  config.py
  data_fetcher.py
  indicators.py
  screener.py
  news_fetcher.py
  ai_analyst.py
  telegram_notifier.py
  db_logger.py
bot.py
main.py
watchlist.json
schema.sql
requirements.txt
.env.example
```

## Catatan risiko

Output adalah bacaan teknikal dan sentimen, bukan rekomendasi investasi berizin. Keputusan akhir tetap perlu cek Bid-Offer dan Broker Summary di Stockbit, serta manajemen risiko pribadi.
