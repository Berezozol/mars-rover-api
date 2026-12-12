# Разведка орбитальных подложек для карты маршрута (Gale, Jezero)

Дата: 2026-12-12. Только отчёт: файлы не скачивались (кроме страниц, листингов и 64 КБ заголовка GeoTIFF), код и база не менялись. Всё, чего не удалось проверить, помечено `[не проверено]`.

## 1. Протяжённость маршрутов (для оценок)

Источник: `data/locations/{M20,MSL}_traverse.json` (полные файлы MMGIS от 2026-11-19; база `mars` не поднималась, фикстуры в `tests/fixtures/upstream/` усечены до 6-7 объектов и для оценок не годятся).

| | Perseverance (M20) | Curiosity (MSL) |
|---|---|---|
| lon, °E | 77.2168 ... 77.4631 | 137.3527 ... 137.4495 |
| lat, °N | 18.4200 ... 18.4997 | -4.8260 ... -4.5891 |
| габарит | ~13.8 x 4.7 км | ~5.7 x 14.0 км |
| вершин | 36 661 | 27 018 |
| площадь коридора ±1 км (круг 1 км вокруг вершин, сетка 50 м) | ~50 км2 | ~47 км2 |
| прямоугольник bbox+1 км | ~106 км2 | ~123 км2 |

Долгота положительна к востоку, широта планетоцентрическая. У Curiosity за MMGIS сбоку нет солов, но координаты те же.

## 2. Найденные продукты

### 2.1 Gale — HiRISE 25 см (основной кандидат)

**MSL Gale Merged Orthophoto Mosaic 25cm** (Calef III, Parker; USGS Astrogeology / JPL / UA), страница: `https://astrogeology.usgs.gov/search/map/mars_msl_gale_merged_orthophoto_mosaic_25cm`, опубликован 2016-10-20 (v3).
- Серый GeoTIFF `https://asc-pds-services.s3.us-west-2.amazonaws.com/mosaic/MSL_Gale_Orthophoto_Mosaic_25cm_v3.tif`: **50.4 ГБ** (HEAD, 200, `Accept-Ranges: bytes`), 180 000 x 280 000 px, 8 бит, 0.25 м/px, bbox lon 137.095...137.854, lat -5.250...-4.069 (из `.lbl`). Для нас слишком велик, не COG.
- **Цветная версия (July 2025): `https://asc-pds-services.s3.us-west-2.amazonaws.com/mosaic/Mars/MSL/MSL_Gale_HiRISE-LRGB_78quads_sharp_cog.tif`** — **1 030 625 379 Б (~1.0 ГБ)**, COG с JPEG-сжатием (q85, YCbCr), 36 000 x 76 000 px, плитки 512x512, 0.25 м/px, `Accept-Ranges: bytes` (читал первые 64 КБ range-запросом). HiRISE RED-мозаика + цветные полосы, слегка «sharpened» (unsharp mask). Авторы цветной: Timothy Parker, Fred J. Calef III.
- CRS из GeoTIFF-тегов: `GCS_INTERPLANETARY,_MARS_2000_SPHERE` (в `.lbl` серого: сфера R=3 396 190 м, планетоцентрическая, East+, LongitudeDomain 180, проекция Equirectangular, центр 0/0, lat_ts=0). Левый верх (8 140 000, -270 000) м, шаг 0.25 м. Перевод в градусы (R=3396190, 59 277 м/°): **lon 137.31...137.47, lat -4.555...-4.875**. Маршрут (137.353...137.449; -4.826...-4.589) внутри; запасы: запад ~2.5 км, восток ~1.2 км, север ~2 км, юг ~2.9 км. Коридор ±1 км помещается; при дальнейшем подъёме на Aeolis Mons к югу запас ~2.9 км, потом потребуется серая 50-ГБ мозаика или новые данные.
- Параметры проекции (lat_ts и т. д.) в GeoKeyDirectory целиком не разбирал: у цветного COG `[не проверено]`; серого брата — по `.lbl` совпадает (lat_ts=0, R=3396190).
- Лицензия: Access Constraints "Please credit authors", Use Constraints "None"; страница: "Citation: Calef III, F. J., & Parker, T. (2016). MSL Gale Merged Orthophoto Mosaic. PDS Annex, U.S. Geological Survey." Продукт USGS/NASA, явной лицензии (CC/PD) на странице нет, но ограничений на использование нет `[формально не проверено — текста лицензии нет]`. Мозаика частично построена из ортофото ESA HRSC (подложка вне HiRISE-покрытия) — условия HRSC (CC BY-SA 3.0 IGO) `[не проверено]`; в зоне коридора данные HiRISE.
- Скачивание: прямой S3, без Cloudflare и капчи (HEAD 200). Сами страницы astrogeology.usgs.gov стоят за Cloudflare, но отдались без проверок обычным GET.

### 2.2 Jezero — HiRISE 25 см

Коллекция `https://astrogeology.usgs.gov/search/map/mars-2020-jezero-crater-landing-site-products` (в ней CTX/HiRISE DTM и ортомозаики USGS).

1. **Mars 2020 TRN HiRISE Orthorectified Image Mosaic** (USGS, 2020-07-24), страница `.../mars_2020_terrain_relative_navigation_hirise_orthorectified_image_mosaic`. Серый, 25 см, 85 600 x 85 952 px (8 бит), equirectangular lat_ts=0, сфера R=3396190, планетоцентрическая, East+, bbox lon 77.2229...77.5840, lat 18.3068...18.6693. Скачивание "6.9 GB" (`https://planetarymaps.usgs.gov/mosaic/mars2020_trn/HiRISE/JEZ_hirise_soc_006_orthoMosaic_25cm_Eqc_latTs0_lon0_first.tif`). **Западный край (77.2229) восточнее западной точки маршрута (77.2168) — на ~360 м не покрывает; для подъёма на западный край нужен MSR.**
2. Вариант JPL для операций: `JEZ_hirise_soc_007_orthoMosaic_25cm_Ortho_blend120.tif`, **3 408 854 746 Б (3.4 ГБ)**, LZW GeoTIFF, **ортографическая проекция с центром на посадке (77.4298E, 18.4663N)** — для нас нужна перепроекция; `planetarymaps.usgs.gov` отвечает 302 (через Cloudflare) на прямой S3-адрес `https://asc-pds-services.s3.us-west-2.amazonaws.com/mosaic/mars2020_trn/HiRISE/JEZ_hirise_soc_007_orthoMosaic_25cm_Ortho_blend120.tif`, `Accept-Ranges: bytes`.
3. **Mars Sample Return TRN HiRISE DTM and Orthoimage Mosaics** (USGS, 2025-02-28, v003, август 2024), страница `.../mars-sample-return-terrain-relative-navigation-hirise-dtm-mosaic`, DOI 10.5066/P13CPYYU. Продолжение на запад от дна кратера по подъёму на кромку — охватывает потенциальный маршрут Perseverance. Архив `.../mosaic/Mars/MSR_TRN_HiRISE_soc_003_USGS_release_aug2024/MSR_TRN_HiRISE_soc_003_USGS_release_aug2024_mosaics.zip` — **5 468 062 403 Б (5.5 ГБ)**; внутри `MSR_hirise_soc_003_Orthomosaic_0.25m_Eqc_latTs0_lon0_First_NoBlend.tif` (эквирект., lat_ts 0, R=3396190; README: "Aligned to CTX reference", аффинная поправка к CTX). Точный bbox MSR-мозаики `[не проверено]` (внутри zip; из страницы — «extend westward from the floor of Jezero crater»). Архив single zip — для чтения нужно скачать целиком (random access по deflate ужасно).
- Лицензия (все три): Access Constraints "None"/"public domain" (у Viking-страницы точно "public domain"; у Jezero "None"), Use Constraints "Please cite authors". Цитирование: Fergason et al. 2020 (TRN, DOI 10.5066/P9QJDP48), Bland, Galuszka, Hare, Mayer, Redding, Wheeler 2024 (MSR, DOI 10.5066/P13CPYYU); данные HiRISE: NASA/JPL-Caltech/University of Arizona.
- Выбор: для коридора Jezero нужны **и** TRN (дно кратера, дельта), **и** MSR (запад) — либо только MSR, если его bbox покрывает всё `[не проверено]`. Серые оба.

### 2.3 CTX (5-6 м/px), контекст кратера

- **Murray Lab Global CTX Mosaic V01**, `https://murray-lab.caltech.edu/CTX/` (Caltech; пайплайн Jay Dickson). 5.0 м/px, equirectangular, 88S-88N, 86 571 снимков, 3 960 плиток 4°x4°, абсолютная ошибка привязки **до 200 м** (по самому описанию). Плитки: `https://murray-lab.caltech.edu/CTX/V01/tiles/MurrayLab_GlobalCTXMosaic_V01_{E###_N##}.zip`, имя по левому нижнему углу (отрицательные: `E136_N-08`). Внутри несжатый GeoTIFF + SeamMap/TiePoints (shp) + PDF + ReadMe.
  - Gale → `E136_N-08` (lon 136-140, lat -8...-4): **1 774 557 393 Б (1.77 ГБ zip)**, HEAD 200, `Accept-Ranges`.
  - Jezero → `E076_N16` (76-80E, 16-20N): **1 813 053 122 Б (1.81 ГБ zip)**, HEAD 200.
  - Несжатый GeoTIFF плитки ≈ 47 328 x 47 328 px = **~2.2 ГБ** (расчёт: 4° x 59 277 м / 5 м).
  - Лицензия: страница **явной лицензии не содержит**. Просьбы: цитировать статью (Dickson et al., Earth & Space Science, DOI 10.1029/2024EA003555), "acknowledge the scientists and engineers at Malin Space Science Systems and JPL"; автор проекта — Jay Dickson (Caltech). Просят качать **по одной плитке за раз** ("to preserve bandwidth"); массовая загрузка допустима, перераспределение производных плиток в тексте не оговорено — **разрешение/уточнение у Caltech `[не проверено]`**, исходные данные CTX — PDS (публичные).
  - Датум плитки (R сферы, lat_ts) в ReadMe внутри zip `[не проверено]`; "equirectangular" по описанию.
- USGS для Jezero: CTX orthorectified image mosaic (TRN, 6 м/px, 2020-07-24, `.../mars_2020_terrain_relative_navigation_context_camera_orthorectified_image_mosaic`), размер `[не проверен]`; для Gale USGS-аналога CTX нет, остаётся Murray.
- Mars Trek (JPL WMTS) CTX-слой `[не проверен]`.

### 2.4 Глобальный слой

- **USGS Mars Viking Global Color Mosaic 925m** (public domain, "Please cite authors"), `https://astrogeology.usgs.gov/search/map/mars_viking_global_color_mosaic_925m`, файл `https://planetarymaps.usgs.gov/mosaic/Mars_Viking_ClrMosaic_global_925m.tif`, **764 МБ**. Эквирект., 925 м/px => ~23 000 x 11 500 px. Вариант MDIM 2.1 232 м (ч/б, `mars_viking_mdim21`) — размер не смотрел.
- **MOLA shaded relief 463 m** (USGS: `mars_mgs_mola_global_color_shaded_relief_463m`), размер `[не проверен]`.
- **JPL Mars Trek WMTS** (`https://trek.nasa.gov/tiles/Mars/EQ/<layer>/1.0.0/WMTSCapabilities.xml`): проверены MOLA ColorShade 463 м и Viking MDIM2.1 ClrMosaic 232 м; Apache, 200, Last-Modified 2017-2018. Тайлы 256 px, JPEG, глобальная географическая сетка (-180..180, верх 90), CRS EPSG:104905, пирамида уровней 0...(MOLA ~9 уровней). Условия использования Trek (массовая выкачка тайлов) `[не проверено]`; с учётом «без внешних вызовов из браузера» лучше нарезать глобальный слой самим из USGS-файла, чем зеркалировать Trek.
- Для карты 14x14 км глобальный слой практически не виден (1 пиксель 925 м = ~15 px на всю ширину); он нужен лишь для миниатюры «где на Марсе». Рекомендация: **не делать**, либо готовить мелкий (~10 МБ) только для миниатюры.

### 2.5 JPL MMGIS (слои подложек)

Своих тайловых слоёв MMGIS на `mars.nasa.gov/mmgis-maps/` не нашли: HEAD `.../mmgis-maps/MSL/Layers/` -> 403 (S3, "Page not found"), как и ранее для `config.json`/`samples.json` (этап 11). Имена тайловых слоёв и их условия `[не проверено]`. Мозаики MMGIS строятся на тех же USGS-HiRISE-продуктах (по аннотациям: JPL-вариант `blend120` «finalized at JPL specifically for surface operations and mapping»).

## 3. Совместимость с нашими координатами

- Траверс: lon/lat East+, планетоцентрические, 0-360 vs ±180 не мешает (Gale 137E, Jezero 77E — одинаково в обоих).
- Продукты USGS: сфера Mars 2000 (IAU 2015) R=3 396 190 м, equirectangular lat_ts=0 -> градусы линейны к пикселям: `lon = X / 59 277.4 м/°`. Перепроекция для привязки по lon/lat **не нужна**, только по масштабу.
- Наша `M_PER_DEG = 59160` (R=3389.5 км) на 0.2% меньше (59 277 м/°): если кадрировать подложку по градусам, расхождения нет; если по метрам — до ~30 м на краю 15-км сцены. Рекомендуется позиционировать плитки по lon/lat (границы тайлов в градусах), а не по метрам.
- В `mapgeo.ts` X = lon * kx (kx, судя по описанию, с учётом cos(lat)); эквирект. lat_ts=0 даёт сжатие по X, не равное cos(lat): у Jezero cos(18.46°) = 0.949 => 5% несоответствия формы, у Gale cos(4.76°) = 0.997 (0.3%). Решение: при нарезке перепроецировать в локальный эквирект. с lat_ts = lat центра маршрута (`gdalwarp -t_srs`), либо в SVG масштабировать изображение по X на cos(lat) (preserveAspectRatio="none").
- Точность привязки: HiRISE-мозаики Gale и Jezero (TRN/MSR) выровнены на опорные продукты USGS/JPL — траверс MMGIS строится JPL на HiRISE-основе, расхождение ожидается порядка метров-десятков метров `[не проверено, нужна визуальная сверка]`. CTX Murray имеет абсолютную ошибку до 200 м и сдвинут относительно HiRISE; на стыке уровней (CTX под HiRISE) возможен видимый шов.

## 4. Оценка размера нашей пирамиды

Допущения: плитки 256 px (с 512 px размер почти тот же, файлов меньше в 4 раза), вокруг коридора добавлено ~30% на полные тайлы, пирамида +33%. JPEG/WebP байт на пиксель — оценка (не измерена): серый HiRISE ~0.15 Б/px (q80), цветной Gale ~0.30 Б/px (источник COG q85 даёт 0.38 Б/px), WebP на 20-30% меньше. Площадь — коридор ±1 км (~50 км2 каждый).

| Слой | пикселей у основания | Gale (цвет) | Jezero (серый) |
|---|---|---|---|
| 25 см, коридор ±1 км | ~0.8 Гпикс (+30% +33% = ~1.4 Гпикс, ~21 тыс. файлов 256 px / ~5 тыс. 512 px) | **~400 МБ** (300-500) | **~210 МБ** (150-300) |
| 50 см | ~0.2 Гпикс (x1.7) | ~100 МБ | ~55 МБ |
| 1 м | ~0.05 Гпикс (x1.7) | ~26 МБ | ~14 МБ |
| CTX 40x40 км, 5 м/px | 64 Мпикс (+33% = 85 Мпикс), серый ~0.12 Б/px | ~10 МБ (до 20) | ~10 МБ (до 20) |
| Глобальный Viking 925 м (весь шар) | 266 Мпикс (+33% = 355 Мпикс), ~0.1-0.15 Б/px | общий: ~35-55 МБ (или ~10 МБ, если до 1.85 км/px) |

Если оставить коридор в виде bbox+1 км (106/123 км2) вместо ±1 км — x2.1-2.6.

## 5. Рекомендация

1. **Gale: HiRISE цветной COG** (1.0 ГБ, готов, JPEG, 25 см) + **CTX Murray E136_N-08** как фон.
2. **Jezero: HiRISE серый** — TRN `soc_006` (6.9 ГБ, дно кратера) **и MSR `soc_003`** (5.5 ГБ, запад); либо только MSR после проверки его bbox. Фон — USGS Jezero CTX 6 м или Murray `E076_N16`.
3. Разрешение: 25 см у основания только в коридоре ±1 км (даёт ~0.2-0.4 ГБ на ровер); на 50 см и 1 м — дешёвые верхние уровни; всего с CTX **~0.45-0.55 ГБ (Gale), ~0.25-0.35 ГБ (Jezero)**, глобальный слой не нужен (или +10 МБ). Итого на VPS **~0.7-1 ГБ** статикой (Caddy), для сравнения: tiles 25 см — только если владелец готов к ~20-25 тыс. файлов на ровер; иначе 512-px плитки.
4. Разовая загрузка: Gale COG 1.0 ГБ + Jezero 6.9 + 5.5 ГБ (или 3.4 ГБ JPL-вариант) + 2 плитки CTX 3.6 ГБ (по одной) = **~17-19 ГБ** трафика, ~25-30 ГБ места на рабочем диске под распаковку (CTX 2.2 ГБ x 2, MSR распаковать). Всё S3 + Apache, без Cloudflare/капч на данных (HEAD без проверок).
5. Шаги: GDAL нет локально (`gdalinfo` не найден) — запускать через Docker (`ghcr.io/osgeo/gdal`) на Windows. `gdal_translate -projwin` (кроп по коридору, `-co COMPRESS` не нужен), `gdalbuildvrt` для TRN+MSR, `gdalwarp -t_srs "+proj=eqc +lat_ts=<lat0> +R=3396190 +lon_0=<lon0> ..."` (локальный эквирект.; без перепроекции — масштаб по cos), для Jezero-ортографики `blend120` — перепроекция обязательна; `gdal_translate -of COG` для промежуточных; нарезка `gdal2tiles.py --profile=raster --xyz` (поддержка JPEG/WebP тайлов зависит от версии GDAL `[не проверено]`) либо pyvips `dzsave`; маска «вне коридора» -> прозрачность/пропуск тайлов; нужна своя таблица «ровер -> bbox в градусах, шаг в градусах/px, уровни». Для SVG `<image>` фронт сам выбирает уровень по масштабу.
6. Риски: (а) лицензия Murray CTX не заявлена явно — запросить у Caltech или заменить USGS-CTX (только Jezero); (б) HRSC-составляющая Gale 25 см (в коридоре HiRISE); (в) размытые/lossy цветные тайлы + sharpening в цветном Gale — не «чистый» научный продукт, подпись обязательна; (г) смещение CTX относительно HiRISE до 200 м (шов); (д) запас Gale по югу ~2.9 км; (е) bbox MSR; (ж) расхождение R (0.2%); (з) поддержка JPEG/WebP в gdal2tiles. Явных запретов на массовую загрузку или распространение производных тайлов у USGS не найдено (public domain, "cite authors"); у Murray — просьба качать по плитке.

## 6. Текст ссылки на источник (предложение для `credit`)

- Gale: "Basemap: HiRISE orthomosaic, NASA/JPL-Caltech/University of Arizona; mosaic by T. Parker and F. J. Calef III (JPL), USGS Astrogeology Science Center."
- Jezero: "Basemap: HiRISE orthomosaics, NASA/JPL-Caltech/University of Arizona; USGS Astrogeology Science Center (Fergason et al. 2020; Bland et al. 2024)."
- CTX: "CTX mosaic: NASA/JPL-Caltech/MSSS; Murray Lab, Caltech (Dickson et al. 2024)."
Финальную формулировку согласует владелец; «одобрение NASA» не упоминать.

## 7. Внешние запросы (~45 штук, интервал >= 1.2 с, общий UA `Mozilla/5.0 (compatible; mars-data-recon/1.0)`, личных данных нет)

| Хост | Что | Зачем |
|---|---|---|
| astrogeology.usgs.gov | 2 HEAD + GET страниц-догадок (200, но «404» в теле), GET `/search?q=..` x2 (SPA, пусто), GET `/search/results?q=Jezero&k1=target&v1=Mars` (JSON 549 КБ), то же с `&q=gale+msl...` (549 КБ) и `p=2` (8 КБ), GET `/ckan/api/3/action/package_search` (404) | найти продукты Astropedia |
| astrogeology.usgs.gov | GET страниц: `mars-2020-jezero-crater-landing-site-products` (19 КБ), `mars_2020_..._hirise_orthorectified_image_mosaic` (35 КБ), `mars-sample-return-..-hirise-dtm-mosaic` (28 КБ), `mars_msl_gale_merged_orthophoto_mosaic_25cm` (28 КБ), `mars_viking_global_color_mosaic_925m` (34 КБ); ckan: `readme.txt` MSR (11 КБ), `.lbl` Jezero TRN и `.lbl` Gale (по 1.5 КБ) | описание, лицензия, размеры, проекция |
| asc-pds-services.s3.us-west-2.amazonaws.com | HEAD x4 (MSR zip x2, Gale color COG, Gale 25 см v3, JEZ_007 ortho) + 1 range GET 64 КБ (`bytes=0-65535`) заголовка Gale color COG | размеры, поддержка range, тэги GeoTIFF |
| planetarymaps.usgs.gov | HEAD JEZ_007 (302 на S3) | проверка редиректа |
| murray-lab.caltech.edu | HEAD и GET `/CTX/` (44 КБ), GET `/CTX/V01/tiles/` (листинг 1.9 МБ), HEAD x2 плиток E076_N16, E136_N-08 | описание, имена и размеры плиток |
| trek.nasa.gov | HEAD и GET `WMTSCapabilities.xml` MOLA 463 м (7 КБ), HEAD тайла 0/0/0.jpg Viking MDIM, GET Capabilities Viking (7 КБ) | устройство WMTS |
| hirise-pds.lpl.arizona.edu | HEAD `/PDS/` | наличие (200) |
| mars.nasa.gov | HEAD `/mmgis-maps/MSL/Layers/` -> 403 | слои MMGIS не найдены (повтор известного) |

Крупнее ~5 МБ ничего не скачивалось (самое большое — листинг 1.9 МБ). Обход защиты не применялся: Cloudflare перед usgs.gov отдал страницы без проверок.

## 8. Вопросы владельцу / что дальше

1. Цвет (Gale) vs серый (Jezero): допустимо ли разнородное оформление? Цветного Jezero-продукта в USGS не найдено `[не проверено]`.
2. Разрешить скачивание ~18 ГБ (по списку п. 5.4) и запрос в Caltech по лицензии CTX либо отказаться от CTX Gale.
3. Для оценок «реальных» байт на пиксель — проба: взять 1-2 кропа HiRISE (по ~5 МБ, range-запросом из COG Gale) — нужна ваша «добро» на такой запрос и GDAL в Docker.
