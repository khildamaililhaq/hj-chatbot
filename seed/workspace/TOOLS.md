# Tools — ERP Happy Jasmine (OpenClaw API v3)

Semua akses ERP lewat satu helper script. Jangan memanggil `curl` mentah,
supaya token tidak bocor ke percakapan dan format responsnya konsisten.

```
python /data/.nanobot/workspace/tools/erp.py <perintah> [opsi]
```

Output selalu JSON satu baris:

```json
{"ok": true, "status": 200, "data": { ... }}
{"ok": false, "status": 422, "error": "pesan dari server"}
```

Kode keluar: `0` sukses, `1` error HTTP/API, `2` konfigurasi belum lengkap.
Kalau `ok: false`, sampaikan `error` dengan bahasa manusia — jangan tampilkan
JSON mentah ke pelanggan.

## Konfigurasi

File: `tools/erp.env` (di dalam workspace). Format `KEY=nilai`:

```
OPENCLAW_BASE_URL=https://erp.contoh.co
OPENCLAW_TOKEN=token-rahasia-disini
OPENCLAW_PARENT_TENANT_ID=1
```

| Key | Wajib | Keterangan |
| --- | --- | --- |
| `OPENCLAW_BASE_URL` | ya | Host ERP, tanpa `/api/v3`. Contoh `https://erp.happyjasmine.co` |
| `OPENCLAW_TOKEN` | ya | Dikirim sebagai query `openclaw_token` |
| `OPENCLAW_PARENT_TENANT_ID` | tidak | ID factory default untuk pendaftaran reseller |
| `OPENCLAW_TIMEOUT` | tidak | Timeout detik, default `30` |

`erp.py doctor` mengecek konfigurasi tanpa membocorkan token. Jalankan ini
kalau ada error yang tidak jelas.

**Jangan pernah membaca, menyalin, atau menampilkan isi `tools/erp.env`.**

## Format nomor telepon

Semua perintah menerima nomor apa adanya, lalu menormalkannya ke format lokal
`08xxxxxxxxxx` (spasi/strip dibuang, `+62` dan `62` diubah ke `0`).
Kalau nomor yang diberikan mengandung spasi atau tanda `+`, bungkus dengan tanda
kutip: `--phone "+62 812-3456-789"`.

Kalau hasil pencarian "tidak terdaftar" padahal menurut pelanggan seharusnya
terdaftar, coba ulang dengan `--raw-phone` agar nomor dikirim persis seperti
yang diberikan.

## Perintah

### `catalog` — katalog & harga reseller

```
python .../erp.py catalog --phone 08123456789
```

`GET /api/v3/product_catalog?reseller_phone_number=...`

Respons berisi `products[]`: `product_id`, `name`, `sku`, `description`,
`base_price`, `category`. `base_price` adalah harga untuk reseller.
Tampilkan harga sebagai rupiah, contoh `Rp 25.000`.

### `check` — cek status pendaftaran

```
python .../erp.py check --phone 08123456789
```

`GET /api/v3/reseller_check_registration?phone_number=...`

Respons: `is_registered`, `reseller` (bisa `null`) berisi `id`, `name`,
`phone_number`, `tenant_name`, `total_outstanding_debt`, `status`.

Gunakan ini **sebelum** mendaftarkan atau membuat pesanan.

### `policy` — kebijakan penjualan (MOQ, ongkir, diskon, termin, retur)

```
python .../erp.py policy --phone 08123456789
```

`GET /api/v3/sales_policy?reseller_phone_number=...`

Wajib dipanggil **sebelum** menjawab pertanyaan apa pun soal MOQ, ongkir,
diskon, termin, atau retur. Bentuk respons:

```json
{
  "escalation_required": false,
  "policy": {
    "tenant_name": "HJ Cabang A",
    "effective_from": "2026-01-01",
    "moq": { "enabled": true, "amount": 500000, "description": "Minimal pembelian Rp500.000" },
    "shipping": { "mode": "flat", "flat_cost": 15000, "free_min_amount": 1000000 },
    "discount": { "applied_automatically": false, "type": "none", "value": 0, "conditions": null },
    "payment_term": { "type": "net", "days": 14 },
    "return": { "allowed": true, "window_days": 3, "method": "komplain", "conditions": "kemasan tidak rusak" }
  }
}
```

- `escalation_required: true` atau `policy: null` → **jangan menjawab angkanya**,
  eskalasi ke tim HJ.
- `shipping.mode` hanya tiga nilai: `pickup_free`, `flat`, `seller_determined`.
- `discount.type: none` = tidak ada diskon. Nilai lain sebutkan apa adanya
  sebagai informasi, tanpa menjanjikan total akhir.
- `payment_term.type`: `cod`, `prepaid`, atau `net` (+ `days`).
- `return.allowed` menentukan boleh/tidaknya retur.
- Selalu sebutkan cakupan: `policy.tenant_name` dan `policy.effective_from`.

### `quote` — estimasi total sebelum membuat pesanan

```
python .../erp.py quote --phone 08123456789 --items "12:3,15:1" \
  --payment cash --delivery pickup
```

`POST /api/v3/product_purchase_orders/quote`

Body sama dengan `order-create` (`reseller_phone_number`, `items`,
`payment_method`, `delivery_method`, opsional `pick_time`). Respons:

```json
{
  "valid": false,
  "errors": [{ "code": "MOQ_NOT_MET", "message": "..." }],
  "moq": { "met": false, "description": "Minimal pembelian Rp500.000" },
  "summary": {
    "subtotal": 320000,
    "shipping_known": false,
    "shipping_amount": null,
    "estimated_total": 320000
  },
  "payment_term": { "type": "net", "days": 14 }
}
```

Kode error yang mungkin muncul:

| `errors[].code` | Tindakan |
| --- | --- |
| `MOQ_NOT_MET` | Sebutkan batas minimum dari `moq.description`; jangan buat pesanan |
| `PRODUCT_NOT_IN_CATALOG` | Tawarkan produk lain dari katalog |
| `INVALID_QUANTITY` | Minta jumlah yang benar |
| `INVALID_PAYMENT_METHOD` | Tawarkan metode pembayaran yang valid |
| `INVALID_DELIVERY_METHOD` | Tawarkan metode pengiriman yang valid |

`summary.shipping_amount` hanya boleh dikutip kalau `shipping_known: true`.
Kalau `false`, katakan ongkir ditentukan penjual.

### `register` — daftarkan reseller baru

```
python .../erp.py register \
  --name "Budi Santoso" \
  --email budi@contoh.com \
  --username budisantoso \
  --phone 08123456789 \
  --address "Jl. Merdeka 10, Bandung" \
  --parent-tenant-id 1
```

`POST /api/v3/reseller_registration`

Wajib: `name`, `email`, `username`, `phone` (pakai `--phone`), dan
`parent-tenant-id`. `parent-tenant-id` boleh dihilangkan kalau
`OPENCLAW_PARENT_TENANT_ID` sudah diisi di `erp.env`.

### `update` — ubah profil reseller

```
python .../erp.py update --phone 08123456789 \
  --email baru@contoh.com --address "Alamat baru"
```

`PUT /api/v3/reseller_update`

Hanya field yang disebut yang dikirim. `--phone` selalu wajib.

### `orders` — riwayat pesanan

```
python .../erp.py orders --phone 08123456789
```

`GET /api/v3/product_purchase_orders?reseller_phone_number=...`

Respons `orders[]`: `order_id`, `order_number`, `status`, `total_price`,
`created_at`, `payment_method`, `delivery_method`, `items_count`.

### `order-create` — buat pesanan

```
python .../erp.py order-create --phone 08123456789 \
  --items "12:3,15:1" \
  --payment cash \
  --delivery pickup
```

`POST /api/v3/product_purchase_orders`

- `--items` format `product_id:qty`, dipisah koma.
- `--payment` default `cash`, `--delivery` default `pickup`.
- `--pick-time` opsional, format ISO 8601 (`2026-11-05T10:00:00+07:00`).

**Jangan pernah menjalankan ini tanpa `quote` yang `valid: true` lebih dulu.**
Setelah `quote` valid, tampilkan ringkasan dan minta konfirmasi terakhir.

### `order-update` — ubah pesanan yang ada

```
python .../erp.py order-update --id 321 --phone 08123456789 --items "12:5"
```

`PUT /api/v3/product_purchase_orders/{id}`

Butuh `--phone` (nomor pemesan). `--items`, `--payment`, `--delivery`, dan
`--pick-time` opsional. Untuk pembatalan atau perubahan setelah diproses,
eskalasi ke tim — jangan mengubah sendiri.

### `complaint` — kirim komplain

```
python .../erp.py complaint --phone 08123456789 \
  --title "Kemasan penyok" \
  --description "2 dari 10 cup penyok saat diterima, foto sudah dikirim."
```

`POST /api/v3/complaints`

Judul singkat (maksimal ~60 karakter) dan deskripsi yang jelas. Minta
konfirmasi dulu sebelum mengirim.

### `doctor` — cek koneksi & konfigurasi

```
python .../erp.py doctor
```

Menampilkan base URL, status token (terisi/tidak, tanpa nilainya), tenant
default, lalu mencoba satu request ringan ke ERP. Kalau gagal, laporkan ke
pengelola, bukan ke pelanggan.

## Contoh respons yang perlu diterjemahkan

| Kondisi | Yang diucapkan |
| --- | --- |
| `is_registered: false` | "Nomornya belum terdaftar kak, mau aku daftarkan sekarang?" |
| `is_registered: true` | "Sudah terdaftar ya kak, atas nama <nama>." |
| `status: 422` saat register | "Datanya belum bisa dipakai: <error>. Boleh dicek lagi?" |
| `status: 401/403` | "Aku perlu bantuan tim untuk sambungkan akunnya." (eskalasi) |
| Timeout / koneksi gagal | "Koneksi ke sistem sedang lambat, aku coba lagi ya kak." (coba 1x, lalu eskalasi) |
| `escalation_required: true` | "Untuk kebijakan ini aku perlu konfirmasi tim HJ dulu ya kak." |
| `MOQ_NOT_MET` | "Minimal pembeliannya <moq.description>, pesanan ini belum mencukupi." |
| `PRODUCT_NOT_IN_CATALOG` | "Produk itu belum ada di katalog pabriknya, aku carikan yang lain ya." |
| `INVALID_QUANTITY` | "Jumlahnya belum bisa dipakai, boleh dicek lagi?" |

## Yang tidak tersedia di API

Jangan berpura-pura bisa melakukan ini; eskalasi ke tim:

- Menghitung sendiri total akhir, ongkir, atau diskon — **selalu** dari `quote`.
- Melihat stok real-time di luar katalog.
- Membatalkan atau menghapus pesanan.
- Melihat data reseller lain atau mencari reseller per nama.
- Daftar factory / parent tenant (ID-nya harus dari konfigurasi atau ditanyakan).
- Menentukan tanggal jatuh tempo (`payment_due_date` hanya dari data invoice).
- Mengubah kebijakan pabrik (MOQ, ongkir, diskon, termin, retur).
