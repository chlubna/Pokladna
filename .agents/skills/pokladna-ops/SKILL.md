---
name: pokladna-ops
description: Provozní postupy a příkazy pro správu pokladny na Debian mini PC (POKLADNA): nasazení změn, logy systemd, diagnostika tiskárny Epson TM-T88V a šuplíku Virtuos C410, kontrola EET 2.0 fronty a záloha/obnova SQLite databáze včetně Google Drive (rclone).
---

# Provozní příručka pokladny (`POKLADNA`)

Server: `pokladna@100.95.234.63` (Tailscale) / `pokladna.local` (LAN), aplikace v `/opt/pokladna/app`, DB v `/opt/pokladna/data/pokladna.db`.

## 1. Nasazení změn z Windows

Používej připravený skript `scripts/deploy.ps1` z kořene workspace (vyžaduje síť / `BypassSandbox: true`):

```powershell
# Nasazení + pytest před restartem + restart + git commit + push
powershell -ExecutionPolicy Bypass -File .\scripts\deploy.ps1 -CommitMessage "Popis zmeny"

# Pouze dokumentace bez restartu a testů
powershell -ExecutionPolicy Bypass -File .\scripts\deploy.ps1 -CommitMessage "Update docs" -NoRestart -SkipTests
```

Cache-busting (`styles.css` a `app.js`) probíhá automaticky podle `mtime` v `pokladna/main.py` — není třeba ručně měnit `?v=XX` v `static/index.html`.

## 2. Kontrola služeb a logů na Debianu

```bash
# Stav hlavní aplikace a timerů
systemctl status pokladna.service --no-pager
systemctl list-timers 'pokladna-*' --no-pager

# Poslední logy aplikace
journalctl -u pokladna.service -n 80 --no-pager

# Logy záloh, uzávěrek a EET údržby
journalctl -u pokladna-backup.service -n 40 --no-pager
journalctl -u pokladna-autoclose.service -n 40 --no-pager
journalctl -u pokladna-eet-renew.service -n 40 --no-pager
```

## 3. Diagnostika tiskárny Epson TM-T88V a šuplíku Virtuos C410

```bash
# Ověření USB zařízení a práv (/etc/udev/rules.d/99-epson-tm-t88v.rules)
lsusb | grep -i epson
ls -la /dev/usb/lp*
groups pokladna

# Rychlý test tisku přes API (lokálně na serveru)
curl -s -X POST http://127.0.0.1/api/printer/test
```

## 4. Kontrola EET 2.0 fronty a certifikátu

```bash
# Stav EET (certifikát, fronta, expirace)
curl -s http://127.0.0.1/api/eet/status | python3 -m json.tool

# Ruční spuštění EET údržby
sudo systemctl start pokladna-eet-renew.service
```

## 5. Záloha a obnova SQLite databáze (lokální + Google Drive)

```bash
# Ruční spuštění zálohy (lokální SQLite backup + upload přes rclone)
sudo systemctl start pokladna-backup.service
journalctl -u pokladna-backup.service -n 20 --no-pager

# Výpis lokálních záloh (.db.gz) a záloh na Google Drive (DB + šifrované EET .p12)
ls -lh /opt/pokladna/backups/
rclone ls gdrive:Pokladna-Backups/

# Bezpečná obnova databáze ze zálohy (vždy nejdřív zastavit službu!)
sudo systemctl stop pokladna.service
cp /opt/pokladna/data/pokladna.db /opt/pokladna/data/pokladna.db.before-restore
gunzip -c /opt/pokladna/backups/pokladna_YYYY-MM-DD_HH-MM-SS.db.gz > /opt/pokladna/data/pokladna.db
rm -f /opt/pokladna/data/pokladna.db-wal /opt/pokladna/data/pokladna.db-shm
sudo systemctl start pokladna.service
```
