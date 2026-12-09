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
- [ ] Spustit `scripts/reset_for_production.py --yes-wipe-test-data` (při zastavené `pokladna.service`).
- [x] `/etc/sudoers.d/pokladna-setup` — ponecháme beze změny pro pohodlné vzdálené updaty (pokladna je jen ve vnitřní síti za `ufw` + Tailscale).
- [ ] Na routeru v květinářství nastavit DHCP rezervaci pro MAC `6c:4b:90:a4:1a:33`.
- [ ] Před 1. 1. 2027 zapnout v Nastavení odesílání EET 2.0 (`eet_enabled=1`).

## Budoucí nápady / rozšíření
- [ ] **Obousměrná integrace platebního terminálu Ingenico Desk/3200 (Fio banka, protokol IFSF):**
  - Automatické předání částky po LAN (TCP/IP klient–server), sjednocená účtenka z Epsonky bez duplicitního lístku z terminálu, stavový automat `CREATED → PENDING → APPROVED / DECLINED / CANCELLED / UNVERIFIED` s recovery dotazem a raw audit logem.
  - Kompletní zadání viz `docs/ingenico-ifsf-zadani.md`.
- [ ] **Jednoduchý online objednávkový systém kytic (web + modul v POS):**
  - Lehký vlastní web (cca 10 druhů kytic, každá 3–5 parametrů: velikost, barva, vzkaz, cena) na free cloudu (např. Cloudflare Pages/Workers), aby fungoval i při vypnutém PC v obchodě.
  - Výběr *Vyzvednutí na prodejně* vs. *Rozvoz* (pásmový ceník podle obcí v okolí Nové Paky) + časové sloty s minimálním předstihem a možností zavřít plný slot.
  - Automatické stahování nových objednávek do nové záložky **Objednávky** v POS (`POKLADNA`) ve stavu *Čeká na potvrzení*.
  - Semionline potvrzení / zamítnutí přímo z POS: automatický e-mail zákazníkovi (příp. s QR platbou u rozvozu) + tlačítko 1-klik **WhatsApp** (`wa.me`) s předvyplněnou zprávou.
  - Tisk „lístku do dílny“ na Epsonce a 1-klik **Namarkovat do pokladny** při vyzvednutí/úhradě.
