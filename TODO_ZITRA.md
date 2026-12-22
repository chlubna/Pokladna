# Stav dokončení – Pokladna (Květinářství)

- [x] **Periferie (Epson TM-T88V + Virtuos C410)** — `udev` pravidlo `deploy/99-epson-tm-t88v.rules`, tisk + šuplík ověřeno.
- [x] **EET 2.0** — SOAP v4.1, offline fronta, ostrý certifikát, CAEET JWT obnova, `pokladna-eet-renew.timer`.
- [x] **Off-site záloha kódu (GitHub)** — soukromý repozitář `git@github.com:chlubna/Pokladna.git` včetně `AGENTS.md`, skillu, `deploy/nosleep.conf` a `deploy/apt-packages.txt`.
- [x] **Off-site záloha DB (Google Drive)** — `rclone` (`gdrive:Pokladna-Backups/`, scope `drive.file`, retence 90 dní) napojený do `scripts/backup_db.py` a `pokladna-backup.service`.
- [x] **Automatizace vývoje** — `scripts/deploy.ps1`, automatický cache-busting (`mtime`) v `pokladna/main.py`, provozní skill `.agents/skills/pokladna-ops/SKILL.md`.
- [x] **Firewall (`ufw`)** — aktivní na Debianu (Tailscale, SSH LAN, HTTP 80 LAN, Avahi mDNS `pokladna.local`).
- [x] **Skript pro čistý start** — připravený `scripts/reset_for_production.py` (se zálohou před smazáním).
- [x] **Dárkové poukazy / vouchery (MPV)** — tlačítko *Poukaz* na číselníku (prodej mimo DPH), tlačítko *Uplatnit poukaz* v modálech Hotově/Kartou, úprava tisku, X/Z-uzávěrek, CSV i EET 2.0.
- [x] **Fronta odchozích rozhraní & upozornění > 6 h** — SQLite fronta `email_outbox` + opakování Google Drive `rclone` záloh, hlášky na spořiči a červený odznak *Fronta* v liště při zpoždění nad 6 hodin.
- [x] **Audit a provozní hardening před ostrým startem** — vyčlenění MPV poukazů mimo DPH a oprava přehledů/statistik bez dvojího započítání, zrušení ruční Z-uzávěrky v UI (jen X + automatické půlnoční Z), příprava DB na Ingenico (`payment_attempts`, karetní sloupce) a QR platby (`bank_transfer`, `order_id`), meziprocesové zámky `fcntl.flock`, `.p12` cache + záloha na Google Drive, komprimované `.db.gz` zálohy s `PRAGMA quick_check`, mutex + 3s timeout na Epson (`/dev/epson-tm-t88v`), hybridní offline svátky (`namedays.py`), půlnoční obnova `state.today`, whitelist `printer_device`, PIN rate-limit a `pytest` před restartem v `deploy.ps1`.

## Zbývá až před ostrým startem v obchodě
- [ ] **Vyčistit frontu testovacích online objednávek** — vymazat testovací objednávky z Cloudflare D1 databáze `kvetinarstvi-orders` (`DELETE FROM orders;`) ještě před startem `pokladna.service` (jinak je synchronizace stáhne zpět do pokladny).
- [x] Spustit `scripts/reset_for_production.py --yes-wipe-test-data` (při zastavené `pokladna.service` — vymaže zkušební doklady, uzávěrky, e-mail/EET frontu i lokální tabulku `orders`) — provedeno 2026-12-17.
- [x] `/etc/sudoers.d/pokladna-setup` — ponecháme beze změny pro pohodlné vzdálené updaty (pokladna je jen ve vnitřní síti za `ufw` + Tailscale).
- [x] **Dokončit router Netgear R6400v2 (FreshTomato, vzdáleně přes `ssh -J pokladna@100.95.234.63 root@192.168.77.1`) po instalaci v květinářství:** (hotovo 2026-12-18; opraven `wisp_autoswitch.sh` na `aes`, `wl0_nbw=20`, `wl0.1` 2.4 GHz ponecháno zapnuté; následně přepnuto na API failover `deploy/wisp_autoswitch.sh` se 4 pozicemi `wisp_ap_1..4`)
  - [x] Vypnout vzdálenou webovou správu z WAN (`remote_management=0`, port `8080` zavřen).
  - [x] Přepnout LAN podsíť z `192.168.1.0/24` na `192.168.77.0/24` (ověřeno: platební terminál se chytil sám).
  - [x] Nastavit statické DHCP rezervace pro `POKLADNA` (`6C:4B:90:A4:1A:33` → `192.168.77.50`), `Redmi-Pad-SE` (`96:97:88:B8:50:60` → `192.168.77.3`) a kameru `VIGI-VYLOHY` (`50:3D:D1:46:95:0B` → `192.168.77.51`, přidáno 2026-12-20).
  - [ ] Až dorazí nový platební terminál, nastavit mu statickou DHCP rezervaci (současný `81799919` běží na DHCP `192.168.77.9`).
  - [x] Stáhnout zálohu konfigurace FreshTomato (uložena mimo git: `C:\Users\chlub\.gemini\antigravity\backups\netgear-r6400v2-freshtomato-2026-12-18.cfg` i `POKLADNA:/opt/pokladna/backups/netgear-r6400v2-freshtomato-2026-12-18.cfg`, `chmod 600`).
- [ ] Před 1. 1. 2027 zapnout v Nastavení odesílání EET 2.0 (`eet_enabled=1`).
- [ ] **Úkoly pro manželku v obchodě:**
  - [ ] Zkontrolovat ze svého telefonu, že funguje Wi-Fi `netis`.
  - [ ] Nastavit v *Nastavení* pokladny svůj mobilní hotspot (do seznamu záložních WISP Wi-Fi sítí).
  - [ ] Změnit PIN pokladny z výchozího `1234` na vlastní.

## Budoucí nápady / rozšíření
- [ ] **Obousměrná integrace platebního terminálu Ingenico Desk/3200 (Fio banka, protokol IFSF):**
  - Automatické předání částky po LAN (TCP/IP klient–server), sjednocená účtenka z Epsonky bez duplicitního lístku z terminálu, stavový automat `CREATED → PENDING → APPROVED / DECLINED / CANCELLED / UNVERIFIED` s recovery dotazem a raw audit logem.
  - Kompletní zadání viz `docs/ingenico-ifsf-zadani.md`.
- [x] **PoC: Online objednávkový systém kytic (`β Objednávky` + Cloudflare web):**
  - Veřejný web **`https://pokladna.chlubna.workers.dev`** (`web-orders/` + kořenový `wrangler.jsonc`, Cloudflare Workers + D1 `kvetinarstvi-orders`, auto-deploy z GitHubu, ověřený Cloudflare MCP plugin `chlubna@gmail.com`).
  - 3 vzorové druhy vazeb × 3 velikosti (300/600/1 000 Kč) × 3 barvy + 3 vzorová rozvozová pásma + živý štítek otevírací doby a vytížení (30 min / 1 h / 3 h).
  - Záložka **`β Objednávky`** v POS: pull sync každých 20 s, zvukový gong, pulzující upozornění přes hodiny ve spořiči, přijetí/odmítnutí s komentářem + e-mail zákazníkovi, tisk **lístku do dílny** na Epsonku a 1-klik **Namarkovat do pokladny** (`order_id`).
- [ ] **Další fáze online objednávek (po zpětné vazbě z provozu):**
  - Vlastní fotky vazeb z květinářství, přesná rozvozová pásma dle obcí v okolí Nové Paky, denní časové sloty s možností zavřít plný slot, samostatné SMTP / vlastní doména, případně QR platba u rozvozu a 1-klik WhatsApp (`wa.me`).
- [ ] **Kamera před výlohou (`TP-Link VIGI C340-W`, `docs/kamera-vigi-navrh.md`):**
  - [x] Fáze 1 nasazena na `POKLADNA` (2026-12-20): `ffmpeg 7.1.6`, `pokladna/camera.py` (ONVIF + 5s RAM pre-roll + 4MP H.264 klipy + tichý 0-Kč `local_diff`), záložka `📷 Kamera` s `2× Detail` živým náhledem a fullscreen lupou + `▶/⏸`, DHCP rezervace `192.168.77.51` na routeru Netgear.
  - [ ] **Montáž v obchodě:** zapojit krátkým LAN kabelem do routeru (`http://192.168.77.51`) → nastavit Wi-Fi `netis` (2,4 GHz) → odpojit kabel → zapnout v *Nastavení* pokladny (`192.168.77.51`) → připevnit u výlohy (odkapová smyčka, finální Privacy Mask, ROI a zóny detekce).
  - [ ] **Fáze 2 (po sběru reálných dat 3–12 m):** doladit `local_diff` ROI/prahy (příp. ořez chodníku) a napojit VLM kontrolu odnesení zboží + varování.
  - [ ] **Fáze 3 (samostatný 21–24" HDMI monitor u `POKLADNA`):** bezobslužný kiosk náhled kamery/kamer (bez myši a klávesnice, bez rušení obsluhy na tabletu).
- [ ] **Vzdálená práce na projektu z polopracovního notebooku přes `pc-obyvak`:**
  - Ponechat `pc-obyvak` (Windows Pro) jako jedinou vývojovou stanici a z notebooku se připojovat přes vestavěnou Vzdálenou plochu (`mstsc` v domácí síti), případně záložně přes prohlížeč (**Chrome Remote Desktop**), bez instalace čehokoli na pracovní NTB.
- [ ] **Noční automatické zamykání + 2 úrovně PINu (probrat s děvčaty):**
  - Časově omezený auto-lock mimo otevírací dobu (nastavitelný čas „od–do“ + nečinnost, např. `18:00–07:00` po `15 min` — přes den bez obtěžování, ráno 1× zadat PIN).
  - Oddělit **Admin PIN** (*Nastavení*, *Uzávěrky* + vše ostatní) a **PIN obsluhy** (odemknutí pokladny, volitelně storno; případně víc pojmenovaných PINů pro přehled v `audit_log`).
