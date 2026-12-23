# Laporan Run run-nasional-penuh-04

- Status: **PASS**
- Percobaan: **1/3**
- Jumlah spot: 269

## Temuan QC

| Check | Status | Owner | Pesan |
|---|---|---|---|
| schema | PASS | app_builder | 269 spot; field kurang: [] |
| schema | PASS | app_builder | panjang seri tidak konsisten: [] |
| schema | PASS | app_builder | likely_fish kurang: [] |
| units | PASS | data_fetcher | nilai di luar satuan wajar: [] |
| timestamps | PASS | data_fetcher | timestamp tidak valid: [] |
| timestamps | PASS | data_fetcher | usia data cuaca 0.1 menit (batas 30 menit) |
| data_consistency | PASS | app_builder | selisih nilai gelombang web vs sumber: [] |
| mapping | PASS | map_mapper | spot di luar bbox: [] |
| mapping | PASS | map_mapper | spot di darat: [] |
| mapping | PASS | map_mapper | spot di luar polygon BMKG: [] |
| mapping | PASS | map_mapper | spot terlalu dekat: [] |
| spots | PASS | map_mapper | jumlah spot: 269 |
| layers | PASS | app_builder | layer hilang: [] |
| layers | PASS | app_builder | layer kosong: [] |
| recommendations | PASS | map_mapper | area dengan rekomendasi < 10: [] |
| recommendations | PASS | map_mapper | area tanpa rekomendasi: [] |
