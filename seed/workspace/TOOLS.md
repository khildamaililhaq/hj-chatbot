# Tools — ERP Happy Jasmine (OpenClaw API v3)

Semua akses ERP lewat satu helper script. Jangan memanggil `curl` mentah,
supaya token tidak bocor ke percakapan dan format responsnya konsisten.

```
python /data/.nanobot/workspace/tools/erp.py <perintah> [opsi]
```

Output selalu JSON satu baris:

```json
{"ok": true, "status": 200, "data": { ... }}
{"ok": false, "status": 422, "error": "pesan dari server", "code": "PHONE_ALREADY_REGISTERED", "details": { ... }}
```

Saat gagal, `error` adalah pesan yang bisa dijelaskan ke orang, `code` (kalau
ada) adalah kode mesin yang harus dibaca untuk menentukan tindakan, dan
`details` berisi body respons asli — misalnya `details.reseller` pada kasus
nomor yang sudah terdaftar.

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

Backend menormalkan sendiri semua format: `0812...`, `+62812...`, `62812...`,
dan `0812-3456-...` dianggap nomor yang sama. Jadi nomor boleh dikirim apa
adanya.

Helper juga menormalkan ke `08xxxxxxxxxx` sebagai kenyamanan (spasi/strip
dibuang, `+62` dan `62` diubah ke `0`). Kalau nomor yang diberikan mengandung
spasi atau tanda `+`, bungkus dengan tanda kutip:
`--phone "+62 812-3456-789"`. Pakai `--raw-phone` kalau ingin nomor dikirim
persis seperti yang diberikan.

## Perintah

### `catalog` — katalog & harga reseller

```
python .../erp.py catalog --phone 08123456789
```

`GET /api/v3/product_catalog?reseller_phone_number=...`

Respons berisi `cold_chain_enabled` (boolean) dan `products[]`: `product_id`,
`name`, `sku`, `description`, `base_price`, `category`, `storage_policy`,
`allowed_storage_types[]`, `default_storage_type`.

- `base_price` adalah harga untuk reseller. Tampilkan harga sebagai rupiah,
  contoh `Rp 25.000`.
- `allowed_storage_types` berisi nilai yang boleh dipakai di item:
  `ambient` (Normal) atau `cold` (Dingin). Kalau `cold` tidak ada di daftar itu,
  jangan tawarkan pilihan dingin untuk produk tersebut.
- `cold_chain_enabled: false` → jangan menawarkan opsi dingin sama sekali.
- `default_storage_type` adalah pilihan kalau reseller tidak menentukan
  (biasanya `ambient`).

### `check` — cek status pendaftaran

```
python .../erp.py check --phone 08123456789
```

`GET /api/v3/reseller_check_registration?phone_number=...`

Respons: `is_registered`, `tenant_selected`, `next_step` (contoh
`choose_tenant`), dan `reseller` (bisa `null`) berisi `id`, `name`,
`phone_number`, `tenant_id`, `tenant_name`, `total_outstanding_debt`, `status`.

- `tenant_selected: false` → akun ada tapi belum punya cabang; pilih cabang
  lewat `erp.py tenants` lalu `erp.py update --parent-tenant-id`.

Gunakan ini **sebelum** mendaftarkan atau membuat pesanan.

### `tenants` — daftar cabang/pabrik untuk pendaftaran

```
python .../erp.py tenants [--q "Bandung"] [--limit 50]
```

`GET /api/v3/tenants?q=...&limit=...`

Hanya berisi cabang level HJ Own/Licensed yang menerima reseller. `q` opsional
(cari nama cabang), `limit` default 50, maksimal 100.

Respons `tenants[]`: `tenant_id`, `name`, `level`, `is_active`, `address`
(bisa `null`). Tampilkan nama (dan alamat singkat bila ada) ke calon reseller,
lalu pakai `tenant_id` yang dia pilih sebagai `parent_tenant_id` saat
`register` maupun `update`.

### `policy` — kebijakan penjualan (MOQ, ongkir, diskon, termin, retur)

```
python .../erp.py policy --phone 08123456789
```

`GET /api/v3/sales_policy?reseller_phone_number=...`

Wajib dipanggil **sebelum** menjawab pertanyaan apa pun soal MOQ, ongkir,
diskon, termin, atau retur. Bentuk respons:

```json
{
  "message": "ok",
  "escalation_required": false,
  "policy": {
    "tenant_id": 3,
    "tenant_name": "HJ Cabang A",
    "effective_from": "2026-01-01",
    "effective_to": null,
    "moq": { "enabled": true, "basis": "amount", "value": 500000, "description": "Minimal pembelian Rp500.000" },
    "shipping": { "mode": "flat", "flat_cost": 15000, "free_min_amount": 1000000, "description": "..." },
    "discount": { "type": "none", "value": 0, "conditions": null, "description": null, "applied_automatically": false },
    "payment_term": { "type": "net", "days": 14 },
    "return": { "allowed": true, "window_days": 3, "method": "komplain", "conditions": "kemasan tidak rusak" },
    "notes": null,
    "updated_at": "2026-01-01T08:00:00+07:00"
  }
}
```

- `escalation_required: true` atau `policy: null` → **jangan menjawab angkanya**,
  eskalasi ke tim HJ.
- `moq.basis` menjelaskan satuan `moq.value` (mis. nominal rupiah atau jumlah).
  **Kutip `moq.description`** untuk pelanggan, jangan merangkai angka sendiri.
- `shipping.mode` hanya tiga nilai: `pickup_free`, `flat`, `seller_determined`.
  `shipping.description` boleh dikutip apa adanya.
- `discount.type: none` = tidak ada diskon. Nilai lain sebutkan apa adanya
  sebagai informasi, tanpa menjanjikan total akhir.
- `payment_term.type`: `cod`, `prepaid`, atau `net` (+ `days`).
- `return.allowed` menentukan boleh/tidaknya retur.
- `policy.notes` (kalau ada) boleh disampaikan sebagai catatan tambahan.
- Selalu sebutkan cakupan: `policy.tenant_name` dan `policy.effective_from`,
  plus `effective_to` kalau tidak `null`.

### `quote` — estimasi total sebelum membuat pesanan

```
python .../erp.py quote --phone 08123456789 --items "12:3,15:1:cold" \
  --payment cash --delivery pickup
```

`POST /api/v3/product_purchase_orders/quote`

Body: `reseller_phone_number`, `items`, `payment_method`, `delivery_method`.
**Tidak ada `pick_time` di quote** — itu hanya untuk `order-create`/`order-update`.

Format `--items`: `product_id:qty` atau `product_id:qty:storage`, dipisah koma.
`storage` adalah `ambient` (Normal) atau `cold` (Dingin); kalau dihilangkan,
backend memakai default produk (`ambient`).

Produk yang sama boleh muncul dua kali dengan storage berbeda, misalnya:
`--items "12:3:cold,12:5"` berarti 3 Teh Tarik Dingin dan 5 Teh Tarik Normal.

Respons sukses (`200`):

```json
{
  "message": "ok",
  "valid": false,
  "errors": [{ "code": "MOQ_NOT_MET", "message": "...", "product_id": null }],
  "line_items": [
    { "product_id": 12, "name": "Teh Tarik Indonesia", "sku": "TTI-01",
      "quantity": 3, "storage_type": "cold", "unit_price": 25000, "line_total": 75000 },
    { "product_id": 12, "name": "Teh Tarik Indonesia", "sku": "TTI-01",
      "quantity": 5, "storage_type": "ambient", "unit_price": 25000, "line_total": 125000 }
  ],
  "summary": {
    "subtotal": 320000,
    "total_quantity": 12,
    "shipping_amount": null,
    "shipping_known": false,
    "estimated_total": 320000
  },
  "moq": { "enabled": true, "basis": "amount", "value": 500000, "met": false, "description": "Minimal pembelian Rp500.000" },
  "discount": {},
  "payment_term": {},
  "return_policy": {},
  "policy": {}
}
```

Quote bisa gagal dengan dua bentuk — **tangani keduanya**:

1. `200` dengan `data.valid: false` → baca `data.errors[].code`.
2. `422` dengan `ok: false` → baca `code` (di root) dan `details.errors[].code`;
   ringkasan tambahan ada di `details.details.summary` dan `details.details.moq`.

Kode error yang mungkin muncul:

| `code` | Tindakan |
| --- | --- |
| `MOQ_NOT_MET` | Sebutkan batas minimum dari `moq.description`; jangan buat pesanan |
| `PRODUCT_NOT_IN_CATALOG` | Tawarkan produk lain dari katalog |
| `INVALID_QUANTITY` | Minta jumlah yang benar |
| `STORAGE_TYPE_NOT_ALLOWED` | Produk ini tidak boleh dengan storage itu; tawarkan pilihan yang ada |
| `COLD_CHAIN_DISABLED` | Cabang belum melayani barang dingin; pakai `ambient` |
| `COLD_STORAGE_UNAVAILABLE` | Barang dingin sedang tidak tersedia; tawarkan normal atau tanya tim |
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
`parent-tenant-id` yang berasal dari daftar `erp.py tenants`.
`parent-tenant-id` hanya boleh dihilangkan kalau `OPENCLAW_PARENT_TENANT_ID`
sudah diisi di `erp.env` dan memang cabang yang dituju.

Kode error `422` yang mungkin:

| `code` | Arti |
| --- | --- |
| `PHONE_ALREADY_REGISTERED` | Nomor sudah punya akun (`details.reseller`) |
| `PARENT_TENANT_REQUIRED` | `parent_tenant_id` belum diisi |
| `PARENT_TENANT_NOT_FOUND` | ID cabang tidak ada |
| `PARENT_TENANT_INVALID_LEVEL` | Level cabang tidak boleh menerima reseller |
| `PARENT_TENANT_NOT_ACCEPTING_RESELLERS` | Cabang sedang tidak menerima reseller |

`details.allowed_levels` (bila ada) berisi level cabang yang diterima.

Kalau nomor sudah dipakai, server membalas `422`:

```json
{"ok": false, "status": 422, "code": "PHONE_ALREADY_REGISTERED",
 "error": "...",
 "details": {"code": "PHONE_ALREADY_REGISTERED", "retryable": false,
             "is_registered": true,
             "reseller": { "id": 9, "name": "Budi Lama", "phone_number": "089999999999" },
             "errors": []}}
```

- `details.is_registered: true` + `details.reseller` → nomor sudah punya akun.
  Jangan ulangi pendaftaran; pakai nomor itu untuk `check`/`catalog`.
- `details.retryable: false` → jangan mencoba perintah yang sama lagi; minta
  perbaikan data atau eskalasi.
- `details.errors[]` berisi daftar kesalahan validasi (string) — jelaskan ke
  pengguna dengan bahasa manusia.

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
`created_at`, `payment_method`, `delivery_method`, `items_count`, dan
`tracking_url` (bisa `null`).

`tracking_url` di daftar ini **tidak** ditampilkan ke reseller; link pelacakan
hanya dikirim sekali pada konfirmasi pembuatan pesanan.

### `order-create` — buat pesanan

```
python .../erp.py order-create --phone 08123456789 \
  --items "12:3:cold,12:5" \
  --payment cash \
  --delivery pickup
```

`POST /api/v3/product_purchase_orders`

- `--items` format `product_id:qty[:storage]`, dipisah koma; `storage` =
  `ambient` (Normal) atau `cold` (Dingin). Produk yang sama boleh dua baris
  dengan storage berbeda.
- `--payment` default `cash`, `--delivery` default `pickup`.
- `--pick-time` opsional, format ISO 8601 (`2026-11-05T10:00:00+07:00`).

Kode error `STORAGE_TYPE_NOT_ALLOWED`, `COLD_CHAIN_DISABLED`, dan
`COLD_STORAGE_UNAVAILABLE` berlaku sama seperti di `quote`.

**Jangan pernah menjalankan ini tanpa `quote` yang `valid: true` lebih dulu.**
Setelah `quote` valid, tampilkan ringkasan dan minta konfirmasi terakhir.

Respons `201` (`data`):

```json
{
  "message": "ok",
  "order_id": 321,
  "order_number": "PO-2026-000321",
  "status": "pending",
  "total_price": 640000,
  "delivery_cost": 15000,
  "payment_term_days": 14,
  "payment_due_date": "2026-11-19",
  "tracking_url": "https://erp.contoh.co/track/PO-2026-000321"
}
```

Semua field kecuali `message`, `order_id`, `order_number`, `status`,
`total_price`, `delivery_cost` bisa `null`. **Kirim `tracking_url` ke reseller
apa adanya kalau tidak `null`; jangan mengarang atau memodifikasi link.**

### `order-update` — ubah pesanan yang ada

```
python .../erp.py order-update --id 321 --phone 08123456789 --items "12:5"
```

`PUT /api/v3/product_purchase_orders/{id}`

Butuh `--phone` (nomor pemesan). `--items` (format sama dengan `order-create`,
termasuk `:cold`), `--payment`, `--delivery`, dan `--pick-time` opsional.
Untuk pembatalan atau perubahan setelah diproses, eskalasi ke tim — jangan
mengubah sendiri.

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
| `code: PHONE_ALREADY_REGISTERED` | "Nomor ini sudah terdaftar kak, atas nama <details.reseller.name>. Mau lanjut pesan dengan akun itu?" |
| `PARENT_TENANT_REQUIRED` / `PARENT_TENANT_NOT_FOUND` | "Cabangnya belum aku pilih, mau lihat daftar cabangnya dulu?" |
| `PARENT_TENANT_INVALID_LEVEL` / `PARENT_TENANT_NOT_ACCEPTING_RESELLERS` | "Cabang itu belum bisa terima mitra baru. Aku carikan cabang lain ya." |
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
