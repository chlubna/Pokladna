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
