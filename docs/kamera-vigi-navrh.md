# Kamera před výlohou (`TP-Link VIGI C340-W`) — návrh, nastavení a lokální test

Tento dokument shrnuje konfiguraci kamery **TP-Link VIGI C340-W**, ověřený lokální prototyp nahrávání s detekcí osob a lokálním diff filtrem (`.local-test/camera/`) a plán integrace do pokladny `POKLADNA`.

---

## 1. Hardware a ověřená konfigurace kamery

- **Model:** TP-Link **VIGI C340-W** (4 MP venkovní Wi-Fi / LAN, IP66, napájení 12 V DC adaptér — není PoE)
- **Ověřená verze:** HW `2.20`, FW `2.0.4 Build 241216 Rel.43399n`, LAN MAC `50:3D:D1:46:95:0B`
- **Fyzický reset:** tlačítko **RESET** pod spodním vodotěsným krytem (2 šroubky, vedle microSD slotu) — podržet 10–15 s při zapnutém napájení.
- **Soukromí a režim:**
  - TP-Link Cloud **vypnutý** (100 % lokální provoz).
  - Nahrávání na microSD v menu *Úložiště* **vypnuté** (SD karta se nepoužívá, ukládání řídí `POKLADNA`).
  - Nastavená **anonymizační maska (Privacy Mask)** na část veřejného chodníku (vypaluje se přímo do RTSP streamu → GDPR + eliminace falešných detekcí z ulice).
- **Obraz a streamy:**
  - **Režim chodba (otočení 90° / 270°):** aktivní — hlavní stream **`stream1`** běží v **`1440×2560`, 20 fps, H.264 High** (`rtsp://<user>:<pass>@<IP>:554/stream1`), podstream `stream2` v `848×480` H.264.
  - **ROI (Region of Interest):** nastavena úroveň `3` (z 1–6) na oblast vystaveného zboží.
  - **ONVIF (port `2020`, `/onvif/device_service` a `/onvif/service`):** plně funkční `CreatePullPointSubscription` + `PullMessages`.
  - **Ověřené AI ONVIF události:** `tns1:RuleEngine/PeopleDetector/People` (`IsPeople=true/false`), `LineCrossDetector/LineCross` (`IsLineCross`), `Intrusion`, `Motion` a **`TPSmartEvent` (`IsUnattendedBaggage=true/false` — tímto kamera hlásí Odebrání / zanechání objektu cca 5–8 s po změně!)**. *(Pozn.: `GetSnapshotUri` VIGI nepodporuje / vrací HTTP 500 — snímky se berou přímo z RTSP nebo uloženého MP4 přes `ffmpeg`.)*
- **Síť a přístup:**
  - Přepnuto na **DHCP (dynamická IP)**, porty `HTTP 80` a `RTSP 554` zapnuté.
  - Přihlašovací údaje (`admin`) jsou uložené v Google Heslech pod budoucí adresou v obchodě **`http://192.168.77.51`** (lokální testovací kopie na Windows PC v git-ignorovaném `.local-test/camera.env`).

---

## 2. Ověřená architektura (dvoustupňový filtr pro 0 Kč u kolemjdoucích)

Abychom nevolali placené VLM na stovky běžných chodců na chodníku (~540 osob/den), běží vyhodnocení ve 2 stupních:

1. **Kruhový pre-roll buffer + ONVIF detekce osob (0 % překódování, 0 Kč):**
   - Jeden lehký proces `ffmpeg` trvale točí 2s MPEG-TS segmenty (`-c:v copy -an`) v kruhovém bufferu v RAM (na Debianu `/dev/shm`, nulové opotřebení SSD).
   - Při ONVIF události `IsPeople=true` označí začátek události; po `IsPeople=false` + doběh (post-roll cca `6–8 s`, sloučí krátká bliknutí) slepí segmenty od `start − 5 s` (pre-roll) do konce přes `ffmpeg -c copy` do `clip.mp4` a vytáhne **4 cílené JPEG snímky**:
     - `frame_01.jpg` — čistá scéna **PŘED** příchodem osoby (díky 5s pre-rollu),
     - `frame_02.jpg`, `frame_03.jpg` — příchod a akce osoby,
     - `frame_04.jpg` — scéna **PO** odchodu osoby.
   - Automatická rotace starých záznamů: **14 dní / max. 20 GB** (15–20s H.264 klip má ~6–8 MB → vejdou se tisíce událostí).

2. **Stupeň 1 — Lokální diff filtr PŘED vs. PO (`local_diff.py`, ~0,1 s CPU, 0 Kč):**
   - Porovná `frame_01` a `frame_04` přes `ffmpeg` + čistý Python (bez OpenCV/NumPy), s kompenzací změny expozice/mraků, ignorováním OSD textu a hledáním souvislého shluku změněných buněk.
   - **Ověřeno živě na testovacích průchodech (2026-12-19):**
     - Průchod kolem bez braní předmětu: `max_cell_score = 17.6`, shluk `0` → **`trigger_vlm: false` (VLM přeskočeno, 0 Kč)**.
     - Odnesení předmětu ze scény: `max_cell_score = 32.9–33.3`, shluk `4–5` buněk → **`trigger_vlm: true`**, vygenerován srovnávací náhled `diff_debug.jpg` (PŘED se žlutým rámečkem + PO s červeným rámečkem přesně na zmizelém předmětu).

3. **Stupeň 2 — VLM ověření (plánováno, jen při `trigger_vlm: true`):**
   - Pošle `diff_debug.jpg` (+ případně `frame_03.jpg` s osobou) do rychlého levného VLM (např. **Gemini 2.5 Flash-Lite / Flash** přes AI Studio API) s dotazem na strukturovaný JSON, zda osoba skutečně vzala vystavené zboží (nebo jde o stín/vítr).
   - Díky lokálnímu filtru půjde do VLM jen ~10–30 dotazů denně (free tier nebo pár Kč/měsíc).

---

## 3. Lokální testovací soubory na Windows PC (mimo Git)

Všechno testování probíhá izolovaně v `.local-test/camera/` (v `.gitignore`, bez zásahu do kódu pokladny):
- `.local-test/camera.env` — IP, port, přihlašovací údaje kamery (a později `GEMINI_API_KEY`).
- `.local-test/camera/vigi_recorder.py` — ONVIF posluchač + kruhový pre-roll buffer + extrakce 4 snímků + automatický lokální diff + rotace disku.
- `.local-test/camera/local_diff.py` — lokální 0-Kč diff filtr PŘED vs. PO s generováním `diff_debug.jpg`.
- `.local-test/camera/run_camera_test.ps1` — spouštěcí skript pro PowerShell (`-Snapshot` nebo živý `--watch`).

---

## 4. Další kroky

1. **Lokální test VLM (`vlm_check.py`):** Napojit 2. stupeň na `GEMINI_API_KEY` a otestovat nad uloženými `diff_debug.jpg` (falešný poplach vs. skutečné odnesení předmětu).
2. **Montáž a síť v obchodě:**
   - Na routeru Netgear (FreshTomato) přidat **statickou DHCP rezervaci `192.168.77.51`** (podle MAC připojeného rozhraní — LAN `50:3D:D1:46:95:0B`, případně Wi-Fi MAC, pokud pojede přes `netis`).
   - Volitelně zakázat kameře přístup do WAN (internetu) na routeru + nastavit NTP na `192.168.77.1` (nebo `tik.cesnet.cz`).
   - Po umístění u výlohy vypnout nadbytečné testovací detekce a nechat jen cílenou zónu zboží (parapety + zem) + Privacy Mask na chodník; pohlídat odkapovou smyčku kabelu a případnou horní stříšku proti dešti na objektiv.
3. **Integrace do `POKLADNA` (Fáze 1 hotová lokálně ve workspace):**
   - Implementováno v `pokladna/camera.py`, API `/api/camera/*` v `pokladna/main.py`, sekce *Kamera před výlohou* v *Nastavení* (heslo uloženo jen lokálně v SQLite DB a v API maskováno) a vypínatelná záložka **`📷 Kamera`** (mezi *Uzávěrky* a *Nastavení*) s přehráváním H.264 MP4, náhledy `diff_debug.jpg` a tlačítkem *Živý snímek*.
   - Před ostrým spuštěním na Debianu doinstalovat `ffmpeg` (`sudo apt install -y ffmpeg`); kruhový buffer se automaticky ukládá do `/dev/shm/pokladna-camera-ring` (RAM, nulové opotřebení SSD) a klipy do `/opt/pokladna/data/camera/`.
4. **Budoucí samostatný 21–24" monitor u `POKLADNA` (bez myši a klávesnice):**
   - Až bude k Lenovu přes HDMI připojen samostatný monitor, přidáme samostatnou lehkou systemd službu (např. `mpv` / KMS-DRM kiosk bez GNOME), která po startu Linuxu zobrazí přímo živý náhled kamery (příp. více kamer) a později VLM varování — bez rušení obsluhy na tabletu pokladny.
