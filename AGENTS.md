# Znalostní báze projektu: Pokladna pro květinářství (`POKLADNA`)

Tento soubor (`AGENTS.md`) slouží jako trvalá paměť projektu pro všechny navazující konverzace v Antigravity. Shrnuje hardware, síť, architekturu, všechna dosavadní rozhodnutí (včetně důvodů *proč* jsme je udělali), pracovní postupy i plán dalších kroků.

---

## 1. Hardware, OS a vzdálený přístup

- **Stroj:** Lenovo ThinkCentre M715q (AMD Ryzen 2400GE, 8 GB RAM, 256 GB SSD), hostname `POKLADNA`.
- **OS:** Debian 13 (Trixie), jádro `6.12.118+deb13-amd64`, Python `3.13.5`, SQLite `3.46.1`, Git `2.47.3`.
- **Režim běhu a zákaz usínání:**
  - *Proč:* Počítač původně usínal po 15 minutách, protože výchozí target zůstal `graphical.target` a běželo `gdm3`/GNOME.
  - *Řešení:* Výchozí boot přepnut na textový `multi-user.target` (`gdm3` zastaveno), zamaskováno všech 5 sleep cílů (`sleep.target`, `suspend.target`, `hibernate.target`, `hybrid-sleep.target`, `suspend-then-hibernate.target` → `masked`) a přidán `/etc/systemd/logind.conf.d/nosleep.conf` (`IdleAction=ignore`).
- **Síť a přístupy:**
  - **Tailscale (trvalá vzdálená správa i po převozu do obchodu):** IP `100.95.234.63` (`pokladna.tailbf4054.ts.net`), účet `chlubna@gmail.com`, expirace klíče vypnutá (*No expiry*).
  - **SSH bez hesla z tohoto Windows PC (`pc-obyvak`):** klíč `C:\Users\chlub\.ssh\id_ed25519` nahraný do `/home/pokladna/.ssh/authorized_keys` (`ssh pokladna@100.95.234.63`).
  - **Sudo:** Po dobu instalací je aktivní `/etc/sudoers.d/pokladna-setup` (`NOPASSWD: ALL`). Před ostrým nasazením zvážit odebrání.
  - **Lokální síť (LAN):** `enp1s0f0` (MAC `6c:4b:90:a4:1a:33`), spravuje `NetworkManager`, aktuálně doma DHCP `192.168.50.124/24` + běží `avahi-daemon` (`http://pokladna.local`).
  - *Proč ponecháno DHCP:* V květinářství může být jiná podsíť routeru — s DHCP se Lenovo po převozu hned připojí a pevná IP se pak nastaví jako DHCP rezervace na routeru v obchodě pro MAC `6c:4b:90:a4:1a:33`.

---

## 2. Architektura aplikace a umístění souborů

- **Na serveru (`POKLADNA`):**
  - `/opt/pokladna/app` — zdrojový kód (verzovaný v Gitu, větev `main`)
  - `/opt/pokladna/venv` — Python 3.13 virtuální prostředí (`fastapi`, `uvicorn`, `pytest`, `httpx`)
  - `/opt/pokladna/data/pokladna.db` — ostrá SQLite databáze (`WAL` režim, `synchronous=FULL`, `foreign_keys=ON`)
  - `/opt/pokladna/backups` — denní online zálohy DB (`pokladna_YYYY-MM-DD_HH-MM-SS.db`, retence 90 dní)
  - `/opt/pokladna/config` a `/opt/pokladna/logs`
- **Lokální zrcadlo na Windows PC (workspace):**
  - `C:\Users\chlub\.gemini\antigravity\scratch\pokladna`
- **Systemd služby na Debianu:**
  - `pokladna.service` — Uvicorn na `0.0.0.0:80` pod neprivilegovaným uživatelem `pokladna` (díky `AmbientCapabilities=CAP_NET_BIND_SERVICE`, takže na tabletu/mobilu není nutné psát port).
  - `pokladna-backup.timer` — každodenní online záloha DB v `03:15` (`Persistent=true`, dožene zálohu po ranním zapnutí, pokud bylo PC přes noc vypnuté).
  - `pokladna-autoclose.timer` — každodenní půlnoční uzávěrka v `00:05` (`Persistent=true`).

---

## 3. Klíčová produktová a technická rozhodnutí (co a proč)

1. **Webový terminál + „mozek na Lenovu“:**
   - Hlavní displej na pultu je **Redmi Pad SE (11", na šířku)** ve **Fully Kiosk Browseru**.
   - *Proč:* Tiskárna Epson i šuplík Virtuos jsou připojené přímo do Lenova. Když tablet klekne (vybití, pád), prodavačka otevře `http://pokladna.local` (nebo Tailscale `http://100.95.234.63`) na **jakémkoli mobilu** a okamžitě dál prodává, tiskne i otevírá šuplík.
2. **100% offline frontend (žádné externí CDN) + čitelnost pro brýle na blízko:**
   - Vizuální styl vychází 1:1 z oblíbeného PoC (tmavý displej kalkulačky `slate-900`, tmavé lišty `slate-800`, 3D tlačítka s `border-bottom`, jemné kliknutí přes Web Audio API), ale je přepsaný do čistého lokálního CSS bez Tailwind CDN a s lokálně nainstalovaným **Inter Variable Fontem** (`static/fonts/InterVariable.ttf`, tloušťka `800–900` včetně české diakritiky).
   - *Proč:* Výpadek internetu v obchodě nesmí nikdy rozhodit vzhled pokladny a prodavačky s brýlemi na blízko potřebují extra tučné, velké číslice a popisky.
3. **Rozložení a ovládání na Redmi Pad SE:**
   - **Horní `26px` tmavý ochranný pruh (`.system-guard-bar`):** Kryje systémové 3 tečky HyperOS (`•••`) uprostřed nahoře, aby prodavačky při klepnutí na záložku *Doklady* nechtěně nemanipulovaly s oknem aplikace.
   - **Tlačítko vlevo nahoře (Celá obrazovka / Obnovit):** Ve Fully Kiosk Browseru rovnou provede `location.reload()` (rychlá aktualizace bez vysouvání bočního menu); v běžném Chrome první klik zapne fullscreen (bez reloadu, aby fullscreen neproblikl zpět) a druhý ho ukončí s reloadem.
   - **Účtenka vlevo (40 %), kalkulačka + 4 druhy zboží vpravo (60 %):** Ergonomické pro praváky.
   - **Bez slev a bez `00`:** Na přání z obchodu kompletně odstraněny slevy (prodává se rovnou za určenou cenu) i tlačítko `00` (široká `0` přes 3 sloupce, funkční sloupec vpravo: `C / Vymazat`, `⌫ / Zpět`, vysoké `× / Kusy`).
   - **4 druhy zboží:**
     1. *Řezané květiny* — červená `#e11d48`, ikona `🌹`
     2. *Živé rostliny* — jasně zelená `#16a34a`, ikona `🪴`
     3. *Potraviny* — jantarová `#f59e0b`, ikona `🍫`
     4. *Ostatní zboží a dekorace* — indigo `#6366f1`, ikona `🎁`
   - **Poznámka / vlastní název položky (`custom_name`):** Klepnutím na položku v košíku lze upravit její název pro tisk na účtenku (např. *„Kytice růží“*), zatímco v uzávěrkách se položka dál sčítá pod svou ze 4 kategorií.
4. **Platby, úspora papíru a ochrana proti dvojkliku:**
   - Modál **Hotově** (2 sloupce na šířku, neklikatelné info *K úhradě* + rychlé bankovky + číselník vrácení) i modál **Kartou** mají dvě velká potvrzovací tlačítka:
     - **S TISKEM** (ikona tiskárny) — uloží doklad, vytiskne účtenku (a u hotovosti otevře šuplík).
     - **BEZ TISKU** (ikona škrtnuté tiskárny) — uloží doklad bez tisku papíru, **u hotovosti šuplík přesto otevře**, a účtenku lze kdykoli dotisknout z *Dokladů*.
   - **Dvojitá ochrana proti dvojkliku:** Okamžité zamčení a zavření modálu v JS + unikátní `client_request_id` na každém košíku s unikátním indexem v SQLite (duplicitní doklad nemůže vzniknout ani při opakování síťového požadavku).
5. **Účetnictví, DPH, neměnnost dokladů (EET 2.0 ready) a storno přes přelom měsíce:**
   - Ceny jsou zadávané s DPH v celých Kč; interně se počítá v celých haléřích (`Decimal`, `ROUND_HALF_UP`, výpočet DPH shora dle § 37 zákona o DPH).
   - Tabulky `receipts`, `receipt_items`, `receipt_vat_summary`, `z_reports` a `audit_log` jsou chráněné SQLite triggery (`BEFORE UPDATE` / `BEFORE DELETE` → `ABORT`). Připravena tabulka `eet_submissions` + SHA-256 otisk dokladu.
   - Číslování dokladů **`RRRRMM-000001`** (souvislá roční řada s viditelným měsícem; denní Z-uzávěrky `Z-RRRRMM-0001`, měsíční `ZM-RRRR-MM`).
   - **Storno (i přes přelom měsíce):** Původní doklad ani stará Z-uzávěrka se nikdy nemaže ani nepřepisuje. Storno vytvoří záporný opravný doklad v aktuálním dni s přímým odkazem (`Storno k dokladu` + `Datum původního` přímo na tištěné účtence, vzájemný proklik v náhledu v UI a sloupec `Datum původního dokladu` v CSV exportu pro účetní). Nelze stornovat 2× (unikátní parciální index).
6. **Automatické půlnoční a měsíční uzávěrky + e-mail účetní:**
   - Každou noc v `00:05` se automaticky uzavře uplynulý den (dny s 0 doklady se přeskakují) a po skončení posledního dne měsíce se vystaví měsíční uzávěrka `ZM-RRRR-MM` (o půlnoci bez tisku na papír).
   - V záložce *Uzávěrky* je historie Z-uzávěrek nefiltrovaná podle horního data a má vlastní přepínač **`Vše / Denní / Měsíční`**. Náhled X-přehledu má přímo v modálu tlačítko **Vytisknout**.
   - **Automatický e-mail:** Měsíční uzávěrka se včetně přiloženého CSV (UTF-8 s BOM, oddělovač `;`) automaticky odešle přes SMTP (`smtp.gmail.com:465` s 16místným Google Heslem aplikace — ověřeno a funkční) na 2 adresy nastavené v *Nastavení* (`petamachkova@gmail.com`, `chlubna@gmail.com`).
7. **PIN zabezpečení, spořič со svátky a nouzový mobilní režim:**
   - **PIN** (výchozí `1234`, PBKDF2-SHA256): V Nastavení volitelné přepínače pro *Vstup do pokladny (nová relace přes `sessionStorage` + tlačítko Zamknout)*, *Storno*, *Nastavení* a *Z-uzávěrku*.
   - **Spořič obrazovky:** Černé pozadí, velké zelené hodiny (`#34b86a`), české datum a **Dnes / Zítra má svátek** (`/api/namedays` přes `svatkyapi.cz`, denní cache). Spouští se po nečinnosti (nastavitelné v *Nastavení*, výchozí 5 min) nebo klepnutím na hodiny v liště; odemyká se lehkým potažením prstu (`touch-action: none` + `touchmove` 16 px) nebo dvojklikem s ochranou proti propadlému kliku na číselník.
   - **Nouzový mobilní režim:** Automaticky se aktivuje na mobilu na výšku (`body.mobile-ui` se spodní lištou košíku a vysouvacím šuplíkem účtenky) i na šířku (`body.mobile-landscape` při výšce `< 520 px`), případně ručně dvojklikem na `🌸 KVĚTINÁŘSTVÍ` v záhlaví (`localStorage` konkrétního zařízení). Na Redmi Pad SE nemění ani pixel.

---

## 4. Pravidla pro úpravy a nasazování (pro AI agenta)

1. Změny zapisuj nejprve do lokálního workspace `C:\Users\chlub\.gemini\antigravity\scratch\pokladna` a poté nahraj přes `scp -o BatchMode=yes` do `pokladna@100.95.234.63:/opt/pokladna/app/`.
2. Při jakékoli úpravě `static/styles.css` nebo `static/app.js` **vždy zvyš cache-busting parametr `?v=XX`** v `static/index.html` (aktuálně `?v=23`).
3. Při změně Python kódu restartuj službu (`sudo systemctl restart pokladna.service`), ověř `systemctl is-active pokladna.service`, spusť testy (`/opt/pokladna/venv/bin/python -m pytest -v`) a commitni změny do Gitu v `/opt/pokladna/app`.
4. Ve Windows PowerShellu 5.1 nepoužívej lokálně `&&` (použij `;`) a u složitějších příkazů s uvozovkami posílej skript přes standardní vstup (`'...' | ssh -o BatchMode=yes pokladna@100.95.234.63 "python3 -"`).

---

## 5. Plán dalších kroků (Zítra – připomenout uživateli!)

1. **Připojení a zprovoznění periferií (Epson TM-T88V + zásuvka Virtuos C410):**
   - Zapojit Epson TM-T88V přes USB a šuplík Virtuos C410 (RJ11/DK) do tiskárny.
   - Zkontrolovat `lsusb` (VID:PID tiskárny) a `/dev/usb/lp0`.
   - Vytvořit trvalé `udev` pravidlo (`/etc/udev/rules.d/99-epson-tm-t88v.rules`) pro zápis bez root práv (skupina `lp` / uživatel `pokladna`) a uložit ho i do `deploy/`.
   - V *Nastavení* přepnout tiskárnu z `mock` na `epson_usb`, otestovat českou diakritiku (`CP852`), střih papíru a otevírání šuplíku (při platbě hotově s tiskem, bez tisku i ručním tlačítkem *Šuplík*).
2. **Off-site zálohování (připomenout!):**
   - **Kód + konfigurace Linuxu:** Nahrát `/opt/pokladna/app` (včetně `deploy/` systemd jednotek, `nosleep.conf`, `udev` pravidla a seznamu ručně instalovaných balíčků) do **soukromého GitHub repozitáře**.
   - **Databáze SQLite mimo obchod:** Nainstalovat a propojit **`rclone` → Google Drive** (`chlubna@gmail.com`, složka `Pokladna-Backups/`) a přidat automatický upload přímo do denního `pokladna-backup.service`.
3. **Čistý start před ostrým provozem v květinářství:**
   - Jednorázově vymazat zkušební transakční data (`receipts`, `receipt_items`, `receipt_vat_summary`, `z_reports`, `print_log`, `eet_submissions`, `audit_log` + reset sekvencí), přičemž **veškerá nastavení** (údaje firmy, 4 kategorie, barvy, DPH, PIN, SMTP a e-maily) zůstanou zachovaná.
   - Zvážit odebrání dočasného `/etc/sudoers.d/pokladna-setup` a zapnutí firewallu `ufw` (povolit SSH, Tailscale a port 80 z LAN).
   - Po převozu do květinářství nastavit na tamním routeru DHCP rezervaci pro MAC `6c:4b:90:a4:1a:33`.
