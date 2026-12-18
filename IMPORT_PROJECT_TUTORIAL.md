# Tutorial: memindahkan (import) proyek dari versi lama ke versi baru

Proyek Anime Frame Studio adalah **satu folder mandiri** (`project.sqlite3` + `proxies/`, `captures/`, `crops/`, `logs/`, `temp/`). Folder ini tidak berada di dalam folder aplikasi, jadi versi baru cukup **membuka folder yang sama**; database dimigrasikan otomatis. Karena itu tidak ada tombol "Import project" terpisah. Ada tiga jalur, urut dari yang paling disarankan:

| Jalur | Kapan dipakai |
|---|---|
| **A. Buka langsung** | Proyek v2.1 / v2.2 / v2.3 yang masih bisa dibuka. Semua data ikut (seleksi, PNG, crop, tag). |
| **B. Proyek baru + impor daftar frame** | Ingin mulai bersih, database lama rusak, atau hanya seleksi yang perlu dipindah. |
| **C. Impor seleksi dari script lama** | Seleksi berupa folder gambar dengan nama file angka (hasil `proxy.py` lama). |

---

## Persiapan (wajib, sekitar 5 menit)

1. **Tutup aplikasi versi lama sepenuhnya.** Proyek yang masih terbuka dikunci (`studio.lock`) dan akan ditolak: *"Proyek sedang dibuka aplikasi lain."*
2. **Backup.** Tutup dulu aplikasinya, lalu salin folder proyek ke tempat lain. Jika folder `captures/` terlalu besar, minimal salin `project.sqlite3`. Backup otomatis aplikasi (`project.sqlite3.bak-v1-…`) hanya dibuat untuk database skema 1, jadi jangan mengandalkannya saja.
3. **Jangan pindahkan atau ganti nama video sumber.** Database menyimpan path video secara **absolut** dan memeriksa ukuran serta waktu modifikasinya. Jika berubah, muncul *"Video changed after import"* (lihat bagian pemindahan di bawah).

---

## Jalur A: buka proyek lama langsung di versi baru

1. Ekstrak zip versi baru ke **folder baru**, misalnya `D:\Tools\AnimeFrameStudio_v2.4.1`. Jangan menimpa folder versi lama; simpan dulu sampai Anda yakin semuanya beres.
2. Jalankan **`Setup_First_Time.bat`** (cukup sekali; memasang uv, membuat `.venv`, memasang PyQt6 dan send2trash).
3. Jalankan **`Start_Windows.bat`**.
4. Tekan **F3** (*Open project*) dan pilih **folder proyek lama**, yaitu folder yang langsung berisi `project.sqlite3` (bukan `captures`, bukan folder induknya). Proyek juga mungkin sudah muncul di *Recent projects* karena pengaturan aplikasi (daftar proyek terbaru, path FFmpeg/FFprobe/mpv, tema) disimpan di Registry Windows dan dipakai bersama oleh semua versi.
5. Aplikasi bekerja otomatis saat membuka:
   - memeriksa integritas database (gagal berarti proyek tidak dibuka dan Anda diberi petunjuk backup);
   - untuk skema 1: membuat `project.sqlite3.bak-v1-<waktu>` (3 terbaru disimpan);
   - meng-upgrade skema 1 → 2 dalam satu transaksi (gagal berarti dibatalkan total);
   - menambah kolom `frame_offset` (default 0) bila proyek berasal dari versi yang belum punya.
6. **Verifikasi**, bandingkan dengan catatan atau tangkapan layar versi lama:
   - tab **Project**: jumlah episode dan label season/episode sama;
   - tab **Selected**: judul tab `4  Selected (N)` menunjukkan jumlah frame yang sama;
   - tab **Selection**: thumbnail tampil;
   - tab **Cropper**: PNG dan crop lama terdaftar.
   Jika ada masalah, lihat log di `%LOCALAPPDATA%\AnimeFrameStudio\logs\app.log`.

### Yang mungkin terjadi setelah migrasi

- **Proxy dibuat ulang sekali.** Profil proxy diperbarui sejak v2.3; saat Anda menjalankan *Generate / resume proxies*, proxy berprofil lama dibangun ulang. Seleksi tetap aman.
- **Capture mpv lama dibuat ulang sekali** jika frame tersebut dipilih untuk di-capture lagi (penanda mekanisme baru `mpv-seek-v1`).
- **Nama folder episode aneh** seperti `hyouka - S01 - ESRC54DFA3FA` berasal dari label otomatis versi lama. Perbaiki dengan: tab Project → **Fix auto labels** `[L]`, lalu tab Settings → **Reorganize existing outputs** `[X]` agar folder proxy/capture/crop dinamai ulang. Reorganize tidak menimpa apa pun; jika ada bentrok nama atau file hilang, operasi dibatalkan. (Backup seluruh folder proyek dulu bila ingin sangat aman.)

### Kembali ke versi lama (rollback)

Proyek yang sudah dimigrasi **tidak bisa dibuka lagi oleh v2.3 atau yang lebih lama** (muncul pesan skema lebih baru). Untuk kembali: tutup aplikasi, ganti nama `project.sqlite3` menjadi `project.sqlite3.migrated`, lalu salin backup Anda (atau `project.sqlite3.bak-v1-…`) menjadi `project.sqlite3`. Perubahan yang dibuat setelah migrasi (seleksi baru, tag karakter) ikut hilang.

---

## Jalur B: proyek baru, lalu impor daftar frame

Jalur ini memindahkan **daftar seleksi saja**. PNG, crop, dan tag karakter tidak ikut.

1. Di **versi lama** (yang punya tab *Frame Numbers*): buka proyek, tab **Frame Numbers**, scope **All episodes**, klik **Export frames**, simpan sebagai **JSON** (disarankan) atau TXT. Ekspor memuat nomor frame yang tampil (nomor sumber + frame shift) dan metadata episode.
2. Di **versi baru**:
   1. **F8** (*Create project*), lalu **Add video folder** dengan video yang sama (path boleh berbeda, isi file harus sama).
   2. Pastikan label **Season dan Episode sama persis** dengan proyek lama. ID episode berbeda antarproyek, jadi pencocokan memakai season dan label episode yang unik.
   3. **Samakan frame shift**: impor mengubah nomor tampilan kembali menjadi indeks sumber memakai shift proyek *penerima*. Jika proyek lama punya shift `+10` pada suatu episode, terapkan shift yang sama di tab Frame Numbers sebelum impor, atau hasilnya bergeser. Jika dua-duanya 0, tidak perlu apa-apa.
   4. Buat **proxy** untuk semua episode yang akan diimpor. Impor ditolak bila proxy frame belum ada.
   5. Tab **Frame Numbers**, **Import frames**, pilih file, pilih mode **Add** (menambah) atau **Replace** (mengganti seleksi hanya pada episode yang ada di file).
3. Seluruh file divalidasi dulu. Jika ada duplikat, episode ambigu, atau frame tidak ditemukan, **tidak ada seleksi yang diubah**. Perbaiki lalu ulangi.
4. Tag karakter (hanya jika proyek lama v2.4): di proyek lama **Kelola… → Ekspor tag**, di proyek baru **Kelola… → Impor tag** (mode Add atau Replace; backup `-preimport-` dibuat otomatis).
5. Setelah itu jalankan **Capture** seperti biasa untuk membuat PNG-nya.

## Jalur C: seleksi dari script lama (nama file angka)

Tab **Selection**, pilih episode yang cocok, **Import legacy selection** `[I]`, pilih folder yang nama filenya angka (= indeks frame sumber, mulai dari 0), lalu isi offset: `0` untuk `proxy.py` bawaan, `-1` bila penomoran mulai dari 1. Proxy episode itu harus sudah dibuat. Lakukan satu episode per satu kali.

---

## Memindahkan proyek ke komputer atau drive lain

- **Salin seluruh folder proyek.** Path proxy, capture, dan crop disimpan **relatif**, jadi folder proyek bebas dipindah.
- **Video sumber** harus ada di **path absolut yang sama** seperti saat diimpor (huruf drive yang sama), dan ukuran serta waktu modifikasinya tidak boleh berubah. Salin video memakai Explorer atau `robocopy /COPY:DAT` agar waktu modifikasi terjaga.
- Aplikasi **tidak punya fitur relink**. Jika path video memang harus berubah dan file-nya identik (termasuk waktu modifikasi), opsi lanjutan adalah mengubah path di database. Lakukan hanya dengan aplikasi tertutup dan backup sudah ada:

  ```python
  import sqlite3
  con = sqlite3.connect(r"D:\Proyek\Hyouka\project.sqlite3")
  con.execute("UPDATE videos SET path = replace(path, ?, ?)", (r"E:\Anime", r"F:\Anime"))
  con.commit(); con.close()
  ```

  Jika waktu modifikasi video berubah, aplikasi tetap menolaknya (*Video changed after import*); untuk kasus itu gunakan Jalur B.

## Pesan galat yang sering muncul

| Pesan | Artinya / tindakan |
|---|---|
| `Proyek sedang dibuka aplikasi lain` | Tutup semua jendela aplikasi (versi lama juga), lalu buka lagi. |
| `Project schema N is newer…` | Proyek dibuat versi yang lebih baru dari aplikasi ini. Pakai versi yang lebih baru. |
| `AFS-DB-001 … failed its integrity check` | Database rusak. Pakai backup (`project.sqlite3.bak-…` atau salinan Anda), atau Jalur B. |
| `Source video is not reachable` | Hubungkan kembali drive atau kembalikan file ke path semula. Data proyek tidak hilang. |
| `Video changed after import` | File video berbeda dari saat diimpor. Buat proyek baru untuk versi video itu (Jalur B). |
