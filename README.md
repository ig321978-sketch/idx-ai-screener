# IDX AI Stock Screener & Analyst Pipeline

Pipeline analisis saham Bursa Efek Indonesia (BEI/IDX): unduh OHLCV harian, hitung indikator teknikal secara mandiri, saring kandidat, minta bacaan Gemini, lalu kirim ringkasan HTML ke Telegram. Pencatatan ke Supabase bersifat opsional.

Proyek ini hanya untuk analisis dan notifikasi. Tidak ada eksekusi order atau trading otomatis.

## Fitur

- Data harian Yahoo Finance lewat `yfinance` (`period=6mo`, `interval=1d`). Kode tanpa `.JK` otomatis ditambah suffix.
- Indikator ditulis tangan dengan pandas/numpy (tanpa `pandas-ta`): SMA 10, SMA 20, RSI 14 Wilder, Parabolic SAR, volume MA 20.
- Screener dua tingkat, maksimal 7 kandidat ke Gemini `gemini-3.5-flash-lite` (SDK resmi `google-genai`).
- Setiap kandidat di laporan Telegram diawali label aksi **Beli**, **Tunggu**, atau **Lewati** plus alasan singkat.
- CLI `main.py`, bot Telegram `bot.py`, jadwal GitHub Actions, dan logger Supabase opsional.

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
| `GEMINI_API_KEY` | Untuk analisis AI | Jika kosong, dry-run tetap mencetak indikator dan melewati Gemini. |
| `TELEGRAM_TOKEN` | Untuk kirim notifikasi / bot | Token bot Telegram. |
| `TELEGRAM_CHAT_ID` | Untuk kirim notifikasi / bot | Chat yang diizinkan. Bot menolak chat lain. |
| `SUPABASE_URL` | Opsional | Jika kosong bersama `SUPABASE_KEY`, logger database dilewati. |
| `SUPABASE_KEY` | Opsional | Service role atau anon key sesuai kebijakan RLS Anda. |

Jalankan `schema.sql` di SQL editor Supabase sebelum mengaktifkan logger. Unique `(ticker, signal_date)` mencegah duplikat di sesi yang sama.

## GitHub Secrets

Di repository: **Settings → Secrets and variables → Actions**, tambahkan:

- `GEMINI_API_KEY`
- `TELEGRAM_TOKEN`
- `TELEGRAM_CHAT_ID`
- `SUPABASE_URL` (boleh kosong)
- `SUPABASE_KEY` (boleh kosong)

Workflow `.github/workflows/idx_screener.yml` memakai Python 3.11, memasang `requirements.txt`, lalu menjalankan `python main.py`.

Jadwal (hari bursa Senin–Jumat):

- `45 4 * * 1-5` = 11:45 WIB, sebelum tutup sesi 1
- `40 8 * * 1-5` = 15:40 WIB, sebelum tutup sesi 2
- `workflow_dispatch` untuk jalan manual

## Menjalankan CLI

Dari root repository:

```bash
# Pindai watchlist, analisis AI, kirim Telegram, catat Supabase jika dikonfigurasi
python main.py

# Sama seperti di atas, tetapi hanya cetak ke terminal
python main.py --dry-run

# Satu saham, lewati filter screener
python main.py --ticker IMPC

# Satu saham + dry-run (indikator tetap dicetak meski GEMINI_API_KEY kosong)
python main.py --ticker IMPC --dry-run
```

Jika unduhan Yahoo gagal, fetcher mencoba ulang lalu mencatat error. Satu ticker yang gagal tidak menghentikan pemindaian watchlist.

## Bot Telegram

```bash
python bot.py
```

Perintah (hanya `TELEGRAM_CHAT_ID`):

- `/start` dan `/help`
- `/analisa <KODE>`
- `/scan`
- `/watchlist`
- `/add <KODE>` — divalidasi dulu ke yfinance
- `/remove <KODE>`

Pesan memakai `parse_mode=HTML`.

## Watchlist

`watchlist.json` berisi 26 kode likuid tanpa suffix `.JK`:

IMPC, BBCA, BBRI, BMRI, BBNI, TLKM, ASII, UNVR, ICBP, INDF, KLBF, ANTM, MDKA, ADRO, PTBA, ITMG, UNTR, SMGR, INTP, CPIN, JPFA, ACES, MAPI, ERAA, EXCL, ISAT.

## Definisi indikator

Semua dihitung di `src/indicators.py`.

- **SMA 10 / SMA 20**: rata-rata sederhana harga penutupan.
- **RSI 14 Wilder**: rata-rata gain/loss pertama adalah SMA dari 14 perubahan pertama; berikutnya `avg = (prev_avg * 13 + current) / 14`.
- **Parabolic SAR**: aturan Wilder/TradingView, AF awal 0.02, kenaikan 0.02, maksimum 0.20. Diinisialisasi dari dua bar pertama. `sar_bullish` benar jika SAR di bawah close. `sar_just_flipped` benar jika SAR berbalik bullish dalam 1–3 bar terakhir.
- **Volume MA 20** dan **vol_ratio** = volume hari ini / MA volume 20.
- **high_20d / low_20d**: high tertinggi dan low terendah dari 20 bar terakhir **termasuk** bar terbaru (resistansi/support terdekat).
- **upper_shadow_ratio**: `(high - max(open, close)) / (high - low)`, atau 0 jika high = low. Nilai tinggi memperingatkan potensi false breakout.

### Status MA

Prioritas: `GOLDEN_CROSS`, lalu `BULLISH_ALIGNED`, lalu `BREAKOUT_MA`.

- **GOLDEN_CROSS**: MA10 memotong ke atas MA20 hari ini (`ma10_prev <= ma20_prev` dan `ma10 > ma20`).
- **BULLISH_ALIGNED**: `close > ma10 > ma20`.
- **BREAKOUT_MA**: `close > ma10` dan `close > ma20`, `ma10 < ma20`, dan MA10 sedang naik (`ma10 > ma10_prev`) sehingga mendekati MA20 dari bawah.
- **BEARISH**: `close < ma20`, atau `ma10 < ma20` dengan struktur lemah.
- **CONSOLIDATION**: kasus campuran lainnya.

## Aturan screener

**Tier 1 (sinyal kuat)**

- `sar_bullish`
- `close > ma10` dan `close > ma20`
- `45 <= rsi14 <= 68`
- `vol_ratio >= 1.2`

**Tier 2 (watchlist / konfirmasi volume)**

- `sar_bullish`
- `close > ma10` dan `close > ma20`
- `45 <= rsi14 <= 70`
- `vol_ratio < 1.2` → flag `NEEDS_VOLUME_CONFIRMATION`

Skor komposit: `min(vol_ratio, 3.0)` + 1.0 jika SAR baru flip + 1.5 untuk `GOLDEN_CROSS` + 1.0 untuk `BULLISH_ALIGNED` + 0.7 untuk `BREAKOUT_MA`. Urutan: skor menurun, lalu Tier 1 di atas Tier 2 jika skor seri. Paling banyak 7 kandidat dikirim ke Gemini.

Laporan Telegram (Gemini atau fallback jika Gemini dilewati) mengawali setiap kandidat dengan satu label:

- **Beli**: Tier 1 dengan konfirmasi volume (`vol_ratio` minimal 1.2), SAR bullish, dan harga di atas MA10 serta MA20.
- **Tunggu**: Tier 2 atau flag `NEEDS_VOLUME_CONFIRMATION`, kecuali struktur jelas lemah atau bertentangan.
- **Lewati**: struktur lemah atau saling bertentangan (SAR tidak bullish, harga tidak di atas MA, atau status MA `BEARISH` / `CONSOLIDATION`).

Label memakai angka indikator yang sudah dihitung. Harga tidak dikarang. Keputusan akhir tetap perlu cek Bid-Offer dan Broker Summary di Stockbit.

## Struktur

```
.github/workflows/idx_screener.yml
src/
  config.py
  data_fetcher.py
  indicators.py
  screener.py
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

Output adalah bacaan teknikal, bukan rekomendasi investasi berizin. Keputusan akhir tetap perlu cek Bid-Offer dan Broker Summary di Stockbit, serta manajemen risiko pribadi.
