# Stav dokončení – Pokladna (Květinářství)

- [x] **Periferie (Epson TM-T88V + Virtuos C410)** — `udev` pravidlo `deploy/99-epson-tm-t88v.rules`, tisk + šuplík ověřeno.
- [x] **EET 2.0** — SOAP v4.1, offline fronta, ostrý certifikát, CAEET JWT obnova, `pokladna-eet-renew.timer`.
- [x] **Off-site záloha kódu (GitHub)** — soukromý repozitář `git@github.com:chlubna/Pokladna.git` včetně `AGENTS.md`, skillu, `deploy/nosleep.conf` a `deploy/apt-packages.txt`.
- [x] **Off-site záloha DB (Google Drive)** — `rclone` (`gdrive:Pokladna-Backups/`, scope `drive.file`, retence 90 dní) napojený do `scripts/backup_db.py` a `pokladna-backup.service`.
- [x] **Automatizace vývoje** — `scripts/deploy.ps1`, automatický cache-busting (`mtime`) v `pokladna/main.py`, provozní skill `.agents/skills/pokladna-ops/SKILL.md`.
- [x] **Firewall (`ufw`)** — aktivní na Debianu (Tailscale, SSH LAN, HTTP 80 LAN, Avahi mDNS `pokladna.local`).
- [x] **Skript pro čistý start** — připravený `scripts/reset_for_production.py` (se zálohou před smazáním).

## Zbývá až před ostrým startem v obchodě
- [ ] Spustit `scripts/reset_for_production.py --yes-wipe-test-data` (při zastavené `pokladna.service`).
- [ ] Volitelně odebrat `/etc/sudoers.d/pokladna-setup`.
- [ ] Na routeru v květinářství nastavit DHCP rezervaci pro MAC `6c:4b:90:a4:1a:33`.
- [ ] Před 1. 1. 2027 zapnout v Nastavení odesílání EET 2.0 (`eet_enabled=1`).

## Budoucí nápady / rozšíření
- [ ] **Jednoduchý online objednávkový systém kytic (web + modul v POS):**
  - Lehký vlastní web (cca 10 druhů kytic, každá 3–5 parametrů: velikost, barva, vzkaz, cena) na free cloudu (např. Cloudflare Pages/Workers), aby fungoval i při vypnutém PC v obchodě.
  - Výběr *Vyzvednutí na prodejně* vs. *Rozvoz* (pásmový ceník podle obcí v okolí Nové Paky) + časové sloty s minimálním předstihem a možností zavřít plný slot.
  - Automatické stahování nových objednávek do nové záložky **Objednávky** v POS (`POKLADNA`) ve stavu *Čeká na potvrzení*.
  - Semionline potvrzení / zamítnutí přímo z POS: automatický e-mail zákazníkovi (příp. s QR platbou u rozvozu) + tlačítko 1-klik **WhatsApp** (`wa.me`) s předvyplněnou zprávou.
  - Tisk „lístku do dílny“ na Epsonce a 1-klik **Namarkovat do pokladny** při vyzvednutí/úhradě.
- [ ] **Dárkové poukazy / vouchery (víceúčelový poukaz MPV v POS):**
  - Nejdříve potvrdit s účetní podobu řádků v Z-uzávěrce (příp. evidenci pro EET 2.0 od 1. 1. 2027: *určeno k následnému čerpání* / *čerpání*).
  - Prodej poukazu na 2 kliknutí (částka + Hotově/Kartou, účtováno *mimo DPH*, potvrzení o koupi).
  - Uplatnění poukazu při platbě košíku (normální namarkování zboží se správnou sazbou 12 % / 21 % DPH, odečet hodnoty poukazu + případný doplatek Hotově/Kartou).
  - Samostatné řádky v Z-uzávěrce: *Prodej poukazů (mimo DPH)* a *Uplatněné poukazy*.
