# Plán na zítra – Pokladna (Květinářství)

1. **Periferie (Epson TM-T88V + Virtuos C410)**
   - Připojit tiskárnu přes USB, ověřit `lsusb` (VID:PID).
   - Vytvořit `udev` pravidlo (`/etc/udev/rules.d/99-epson-tm-t88v.rules`) pro přístup bez root práv (skupina `lp` / uživatel `pokladna`) a uložit ho i do `deploy/`.
   - Přepnout v Nastavení režim tiskárny z `mock` na `epson_usb`, otestovat českou diakritiku (`CP852`), střih papíru a otevírání šuplíku **Virtuos C410** (při platbě hotově s tiskem, bez tisku i ručním tlačítkem).

2. **Off-site zálohy + zefektivnění vývoje (připomenout!)**
   - **Zdrojový kód + konfigurace Debianu:** Nahrát `/opt/pokladna/app` do **soukromého GitHub repozitáře** (včetně `deploy/` systemd jednotek, `nosleep.conf`, `udev` pravidla a seznamu balíčků) a sjednotit Git i v lokální složce na Windows.
   - **SQLite databáze mimo obchod:** Nainstalovat a nastavit **`rclone` → Google Drive** (`chlubna@gmail.com`, složka `Pokladna-Backups/`) a napojit upload přímo do denního `pokladna-backup.service`.
   - **Automatizace nasazení a údržby:**
     - Přidat jednoduchý nasazovací skript `scripts/deploy.ps1` (sync / git, restart `pokladna.service`, `pytest`, ověření stavu).
     - Automatický cache-busting (`mtime`) pro `styles.css` a `app.js` přímo v `pokladna/main.py` místo ručního přepisování `?v=XX`.
     - Založit jeden malý projektový skill (`.agents/skills/pokladna-ops/SKILL.md`) pro provozní rutiny (deploy, `journalctl`, diagnostika Epsonu, obnova DB z Google Drive).

3. **Přechod do ostrého provozu**
   - Jednorázově vyčistit zkušební doklady, Z-uzávěrky, `print_log`, `eet_submissions` a `audit_log` (při zachování všech nastavení, 4 kategorií, PINu a SMTP).
   - Zvážit odebrání dočasného `/etc/sudoers.d/pokladna-setup` a případné zapnutí firewallu `ufw` (povolit SSH, Tailscale a port 80 z LAN).
   - Po převozu do květinářství nastavit na tamním routeru DHCP rezervaci pro MAC `6c:4b:90:a4:1a:33`.
