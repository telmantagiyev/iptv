# iptv

Azərbaycan, Türkiyə, Rusiya və beynəlxalq kanalların şəxsi playlisti və proqram cədvəli (EPG).
Gündə 3 dəfə (Bakı vaxtı ilə 05:23, 13:23, 21:23) avtomatik yenilənir.

**TV-yə yazılan link**:

    https://raw.githubusercontent.com/telmantagiyev/iptv/live/playlist.m3u

EPG linki playlistin içindədir. Tətbiq onu özü tanımasa:

    https://raw.githubusercontent.com/telmantagiyev/iptv/live/guide.xml.gz

## Nə işləyir, nə işləmir

`live` budağındakı `STATUS.md` faylına bax: hər kanalın linki və EPG mənbəyi orada yazılıb.

## Kanal əlavə etmək və ya dəyişmək

`channels.json` faylını aç, kanalın sətrini dəyiş və yadda saxla. Bir neçə dəqiqəyə `live` budağı yenilənir.
Kanalların nömrəsi fayldakı sıradır.

- `url`: yayım linki
- `guide`: EPG mənbəyi və oradakı kanal kodu; birincisi əsasdır, bitən yerdən növbətisi davam edir; heç biri yoxdursa `[]`

## Fayllar

- `channels.json`: kanallar və EPG mənbələri
- `update.py`: playlist və EPG-ni yığan skript
- `tests/`: skriptin testləri
- `.github/workflows/update.yml`: cədvəl üzrə işə salma

Yayımlar bu repoda saxlanmır, burada yalnız kanalların açıq linkləri var.
