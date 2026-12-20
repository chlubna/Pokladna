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
  - **Sudo:** Aktivní `/etc/sudoers.d/pokladna-setup` (`NOPASSWD: ALL`) — záměrně ponecháváme i v ostrém provozu pro pohodlné vzdálené updaty (pokladna je jen ve vnitřní síti za `ufw` + Tailscale).
  - **Lokální síť (LAN) a router v obchodě:**
    - **Router:** Netgear R6400v2 (FreshTomato `2026.5 K26ARM USB AIO-128K`), LAN podsíť **`192.168.77.0/24`**, brána **`192.168.77.1`**, WAN remote management vypnutý (`remote_management=0`).
    - **SSH na router (pouze přes jump host):** `ssh -J pokladna@100.95.234.63 root@192.168.77.1` *(pozor: FreshTomato má `shlimit` na portu 22 — dávkuj příkazy do jednoho SSH spojení)*.
    - **Statické DHCP rezervace:** `POKLADNA` `enp1s0f0` (`6C:4B:90:A4:1A:33`) → **`192.168.77.50`** (+ `avahi-daemon` `http://pokladna.local`), `Redmi-Pad-SE` (`96:97:88:B8:50:60`) → **`192.168.77.3`**. Platební terminál zůstává na dynamickém DHCP do výměny za nový.
    - **Wi-Fi:** `eth1` (`wl0`, 2,4 GHz, 20 MHz, WPA2-AES) jako WISP klient na `paskalwlan` (kanál 8); `eth2` (5 GHz, kanál 36) a virtuální `wl0.1` (2,4 GHz — **ponechat zapnutou** pro 2,4 GHz zařízení) jako AP `netis`.
    - **Zálohy `.cfg` routeru (mimo Git!):** `C:\Users\chlub\.gemini\antigravity\backups\netgear-r6400v2-freshtomato-*.cfg` a `/opt/pokladna/backups/` (`chmod 600`).
    - **Automatický WISP failover & offline hlášení:** V *Nastavení* pokladny jsou 4 pozice `wisp_ap_1..4` (SSID + heslo v pořadí priority). Router si je každé 2 minuty stahuje přes `GET http://192.168.77.50/api/router/wisp-list` (`Authorization: Bearer <token>`, omezeno na IP `192.168.77.1`, prostý text `SSID<TAB>HESLO`) do `/tmp/wisp_ap_list` (RAM cache + fallback na 3 pevné sítě v NVRAM). Čistá šablona bez hesel/tokenu je v `deploy/wisp_autoswitch.sh` (nikdy nevolá `nvram commit`, návrat na 1. síť každých 30 min). Při výměně routeru stačí nastavit LAN `192.168.77.1`, sladit `wisp_api_token` ↔ SQLite `wisp_router_token` a u jiného firmwaru (OpenWrt/MikroTik) upravit jen `scan_ssids` a `switch_to`. Pokladna zároveň 1×/min testuje TCP `1.1.1.1:53` / `8.8.8.8:53` a při výpadku **≥ 15 min** zobrazí upozornění v horní liště i ve spořiči.

---

## 2. Architektura aplikace a umístění souborů

- **Na serveru (`POKLADNA`):**
  - `/opt/pokladna/app` — zdrojový kód (verzovaný v Gitu, větev `main`)
  - `/opt/pokladna/venv` — Python 3.13 virtuální prostředí (`fastapi`, `uvicorn`, `pytest`, `httpx`)
  - `/opt/pokladna/data/pokladna.db` — ostrá SQLite databáze (`WAL` režim, `synchronous=FULL`, `foreign_keys=ON`)
  - `/opt/pokladna/backups` — denní online komprimované zálohy DB (`pokladna_YYYY-MM-DD_HH-MM-SS.db.gz`, kontrola `PRAGMA quick_check`, retence 90 dní)
  - `/opt/pokladna/config` a `/opt/pokladna/logs`
- **Lokální zrcadlo na Windows PC (workspace):**
  - `C:\Users\chlub\.gemini\antigravity\scratch\pokladna`
- **Systemd služby na Debianu:**
  - `pokladna.service` — Uvicorn na `0.0.0.0:80` pod neprivilegovaným uživatelem `pokladna` (díky `AmbientCapabilities=CAP_NET_BIND_SERVICE`, takže na tabletu/mobilu není nutné psát port).
  - `pokladna-backup.timer` — každodenní online záloha DB v `03:15` (`Persistent=true`, dožene zálohu po ranním zapnutí, pokud bylo PC přes noc vypnuté).
  - `pokladna-autoclose.timer` — každodenní půlnoční uzávěrka v `00:05` (`Persistent=true`).
  - `pokladna-eet-renew.timer` — každodenní kontrola EET 2.0 fronty a automatické obnovy certifikátu v `04:00` (`Persistent=true`).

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
   - **Dárkové poukazy (MPV, `category_id=5`):** Prodej poukazu je zcela mimo předmět DPH (nevstupuje do `receipt_vat_summary` ani do `Základu DPH`). V přehledech, X/Z-uzávěrkách i HTML statistikách majitelce je oddělena *Tržba za zboží (s DPH)* od *Bilance poukazů (prodáno / uplatněno)* a *Přijatých plateb (hotovost / karta)* bez dvojího započítání.
   - Tabulky `receipts`, `receipt_items`, `receipt_vat_summary`, `z_reports` a `audit_log` jsou chráněné SQLite triggery (`BEFORE UPDATE` / `BEFORE DELETE` → `ABORT`). Připravena tabulka `eet_submissions`, tabulka `payment_attempts` (pro budoucí Ingenico IFSF), volitelné karetní sloupce + `order_id` a platební metoda `bank_transfer` (pro budoucí QR platby online objednávek) + SHA-256 otisk dokladu.
   - Číslování dokladů **`RRRRMM-000001`** (souvislá roční řada s viditelným měsícem; denní Z-uzávěrky `Z-RRRRMM-0001`, měsíční `ZM-RRRR-MM`).
   - **Storno (i přes přelom měsíce):** Původní doklad ani stará Z-uzávěrka se nikdy nemaže ani nepřepisuje. Storno vytvoří záporný opravný doklad v aktuálním dni s přímým odkazem (`Storno k dokladu` + `Datum původního` přímo na tištěné účtence, vzájemný proklik v náhledu v UI a sloupec `Datum původního dokladu` v CSV exportu pro účetní). Nelze stornovat 2× (unikátní parciální index).
6. **Automatické půlnoční a měsíční uzávěrky + e-mail účetní:**
   - Z-uzávěrky probíhají **výhradně automaticky** každou noc v `00:05` (uzavře uplynulý den, dny s 0 doklady přeskakuje; po skončení měsíce vystaví měsíční uzávěrku `ZM-RRRR-MM` bez tisku na papír). Ruční tlačítko Z-uzávěrky bylo z UI odstraněno; obsluha má k dispozici průběžné **X-přehledy** (*Dnes (X) / Tento měsíc / Vlastní období*) s náhledem i tiskem.
   - V záložce *Uzávěrky* je historie Z-uzávěrek nefiltrovaná podle horního data a má vlastní přepínač **`Vše / Denní / Měsíční`**. Náhled X-přehledu má přímo v modálu tlačítko **Vytisknout**.
   - **Automatický e-mail:** Měsíční uzávěrka se (záměrně bez CSV přílohy – stačí souhrnný text uzávěrky) automaticky odešle přes SMTP (`smtp.gmail.com:465` s 16místným Google Heslem aplikace — ověřeno a funkční) na 2 adresy nastavené v *Nastavení* (`petamachkova@gmail.com`, `chlubna@gmail.com`). Detailní měsíční/roční HTML statistiky chodí jen na `report_email_1` (majitelka).
7. **PIN zabezpečení, spořič se svátky a nouzový mobilní režim:**
   - **PIN** (výchozí `1234`, PBKDF2-SHA256, rate-limit 5 chybných pokusů → 30 s pauza / HTTP `429`): V Nastavení volitelné přepínače pro *Vstup do pokladny (nová relace přes `sessionStorage` + tlačítko Zamknout)*, *Storno* a *Nastavení*. Cesta tiskárny v Nastavení má whitelist (`/dev/epson-tm-t88v` nebo `/dev/usb/lpX`).
   - **Spořič obrazovky a běh kiosku přes půlnoc:** Černé pozadí, velké zelené hodiny (`#34b86a`), české datum a **Dnes / Zítra má svátek** (`/api/namedays` v `pokladna/namedays.py` — vestavěný 100% offline český kalendář 366 dnů + pohyblivé Velikonoce + max. 1× denně tichý pokus o obnovu přes `svatkyapi.cz` s logováním). Hodiny v `app.js` o půlnoci automaticky aktualizují `state.today` i svátky. Spořič se spouští po nečinnosti (výchozí 5 min) nebo klepnutím na hodiny v liště; odemyká se potažením prstu (`touch-action: none` + `touchmove` 16 px) nebo dvojklikem s ochranou proti propadlému kliku.
   - **Nouzový mobilní režim:** Automaticky se aktivuje na mobilu na výšku (`body.mobile-ui` se spodní lištou košíku a vysouvacím šuplíkem účtenky) i na šířku (`body.mobile-landscape` při výšce `< 520 px`), případně ručně dvojklikem na `🌸 KVĚTINÁŘSTVÍ` v záhlaví (`localStorage` konkrétního zařízení). Na Redmi Pad SE nemění ani pixel.
8. **EET 2.0 (SOAP v4.1, offline fronta, automatická obnova certifikátu):**
   - Implementováno v `pokladna/eet/` (`client.py`, `cert_manager.py`, `service.py`) podle oficiálních specifikací `EETXMLSchema.xsd` v4.1 a `caeetapi_jwt.yml` (zákon č. 180/2026 Sb., ostrý start 1. 1. 2027).
   - **Asynchronní odesílání + offline fronta + meziprocesový zámek:** EET 2.0 nevyžaduje tisk kódů na účtenku, takže prodej i storno jsou okamžité bez čekání; background worker odesílá frontu `eet_submissions` na pozadí přes sdílený `httpx.Client` s exponenciálním backoffem (`10 s → 30 s → 2 min → 5 min → 15 min`, při opakování `prvni_zaslani="false"`). Souběh mezi `pokladna.service` a `pokladna-eet-renew.service` (i u `rclone`) chrání `fcntl.flock` (`pokladna/locks.py`), `.p12` certifikát je cachován v paměti a chyby workeru se logují do `journalctl`.
   - **Automatická obnova certifikátu (platnost 366 dnů):** Přes `CAEET API JWT` (`RS256`, header `x5t#S256`) 21 dnů před expirací (ověřeno živě proti ostré produkční CA `https://ca.caeet.gov.cz/api`). Šifrované `.p12` soubory se zálohují i off-site do `gdrive:Pokladna-Backups/eet/`.
   - **Notifikace:** Na spořiči nad hodinami drobným písmem červeně + modře (certifikát ≤ 30 dnů před expirací / selhání obnovy; neodeslaná fronta > 6 h s odpočtem do 48 h). E-maily při selhání obnovy nebo frontě > 24 h chodí jen na `report_email_1` + napevno `chlubna@gmail.com` (nikdy na `report_email_2` účetní).
   - **Aktuální stav:** Na `POKLADNA` je nahraný ostrý certifikát `/opt/pokladna/config/eet/1063638471048.p12` (EIČ `CZ7555063439`, ID jednotky `551803`, platnost do `2027-12-09`), prostředí `production`, odesílání zatím vypnuté (`eet_enabled=0`) do spuštění ostré brány `trzbyeet.gov.cz` k 1. 1. 2027.
9. **Online objednávkový systém (PoC / `β Objednávky` na Cloudflare Workers + D1):**
   - **Veřejný web a cloudové API (100 % zdarma, 24/7):** Zdrojový kód v `web-orders/` (`src/worker.js`, `public/` + 3 ilustrační fotky `kulata.jpg`, `jednostranna.jpg`, `nastul.jpg`), nasazováno automaticky přes GitHub integraci pomocí kořenového `wrangler.jsonc`.
   - **Cloudflare prostředí:** Worker `pokladna` na **`https://pokladna.chlubna.workers.dev`**, D1 databáze `kvetinarstvi-orders` (binding `DB`, ID `055aba37-80c6-458c-8550-a3540ebd3f91`), runtime secret `POS_API_TOKEN`. V Antigravity je nainstalovaný oficiální **Cloudflare MCP plugin** (`cloudflare_cloudflare`), přihlášený na účet `chlubna@gmail.com` — lze přes něj přímo kontrolovat/spravovat Worker i D1.
   - **Synchronizace a modul v POS (`pokladna/orders_sync.py`, tabulka `orders`):** Bezpečný pull z `POKLADNA` každých 20 s přes HTTPS + Bearer token (žádné otevírání portů do obchodu). V UI nová záložka **`β Objednávky`** (vypínatelná v *Nastavení*), přepínač vytížení (`Klid do 30 min` / `Běžné do 1 hod` / `Špička do 3 hod`), zvukový gong (Web Audio API s tlačítkem *Ztišit*), nepřehlédnutelná pulzující karta přímo přes hodiny ve spořiči, přijetí/odmítnutí s komentářem + automatický e-mail zákazníkovi, tisk pracovního **lístku do dílny** na Epsonku (bez otevření šuplíku) a 1-klik **Namarkovat do pokladny** s vazbou `receipts.order_id`.

---

## 4. Pravidla pro úpravy, testování a nasazování (pro AI agenta)

1. **Vždy se před nasazením zeptat na cíl (test / produkce / oboje):**
   - Před každým nasazením změn se uživatele explicitně zeptej, kam změny posíláme: **jen lokální test** (úpravy ve workspace + ověření na `localhost`), **produkce** (POS na Debianu přes `deploy.ps1` a/nebo web objednávek přes `git push` → Cloudflare auto-deploy), nebo **oboje**.
   - **Nikdy netestovat prodej/tisk přímo na ostré pokladně** (`http://100.95.234.63`), jakmile je v obchodě — Tailscale URL slouží pro pasivní produkční kontrolu a nasazování.
2. **Lokální testovací prostředí (end-to-end na Windows `pc-obyvak`):**
   - Běží přímo nad stejným kódem ve workspace, ale se zcela oddělenými daty v `.local-test/` a `.wrangler/` (obě složky + `.venv/` a `.dev.vars` jsou v `.gitignore` a `deploy.ps1` je na produkci nepřenáší).
   - Spouštění na vyžádání: `powershell -ExecutionPolicy Bypass -File .\scripts\run_local_test.ps1` nastartuje najednou lokální **web objednávek** (`http://127.0.0.1:8787`, `scripts/local_worker_server.mjs` nad portable Node.js + vestavěným `node:sqlite`, přímo spouští produkční `web-orders/src/worker.js` proti lokální DB `.local-test/data/web_orders.db`) i **pokladnu** (`http://127.0.0.1:8000`, `uvicorn --reload`, `mock` tiskárna, vypnuté EET a SMTP, napojeno přes `local-dev-token` na lokální `8787`). Volitelně `-ResetDb` vyčistí obě lokální testovací databáze.
   - Lokální testy na Windows: `powershell -ExecutionPolicy Bypass -File .\scripts\test_local.ps1`.
3. **Nasazení na produkci:** Změny zapisuj nejprve do lokálního workspace `C:\Users\chlub\.gemini\antigravity\scratch\pokladna` a poté (po odsouhlasení cíle) nasazuj jedním příkazem přes `powershell -ExecutionPolicy Bypass -File .\scripts\deploy.ps1 -CommitMessage "..."` (přenese soubory včetně `docs/` a `static/fonts/` přes `tar` + `ssh` do `/opt/pokladna/app`, **nejprve** spustí `pytest`, teprve po úspěchu restartuje `pokladna.service` a udělá `git commit` + `push` na Debianu — pozor, `push` zároveň automaticky nasazuje `web-orders/` na Cloudflare Workers).
4. Cache-busting pro `static/styles.css` a `static/app.js` je **automatický** (podle `mtime` v `pokladna/main.py` + `Cache-Control: no-cache` na `index.html`), takže není nutné ručně zvedat `?v=XX`.
5. Provozní příkazy (logy `journalctl`, diagnostika Epsonu, EET fronty, zálohy/obnovy DB) jsou uložené v projektovém skillu `.agents/skills/pokladna-ops/SKILL.md`.
6. Ve Windows PowerShellu 5.1 nepoužívej lokálně `&&` (použij `;`) a u složitějších příkazů s uvozovkami posílej skript přes standardní vstup (`'...' | ssh -o BatchMode=yes pokladna@100.95.234.63 "python3 -"`).
7. **Práce z jiného (polopracovního) notebooku:** Hlavní a jedinou vývojovou stanicí zůstává domácí Windows Pro PC `pc-obyvak` (odpadá instalace Antigravity/Tailscale/SSH klíčů na firemní NTB i synchronizace kódu mezi dvěma PC). Z notebooku na stejné domácí síti se připojuje vzdáleně na `pc-obyvak` přes vestavěnou **Vzdálenou plochu Windows (RDP / `mstsc`)** — na `pc-obyvak` stačí povolit RDP (ověřeno: Windows `Professional`); pokud by firemní NTB blokoval port 3389, záložní bezinstalační variantou přes prohlížeč je **Chrome Remote Desktop** (`remotedesktop.google.com`).

---

## 5. Stav dokončení a zbývající kroky před ostrým startem v obchodě

**Hotovo:**
- Periferie: Epson TM-T88V (`deploy/99-epson-tm-t88v.rules`, `/dev/epson-tm-t88v`, `epson_usb`, `CP852`, `threading.Lock` + 3s non-blocking timeout) + zásuvka Virtuos C410.
- EET 2.0: SOAP v4.1, offline fronta, `fcntl.flock` proti souběhu procesů, in-memory cache `.p12`, ostrý certifikát + CAEET JWT obnova, `pokladna-eet-renew.timer`.
- Účetnictví & příprava DB: MPV dárkové poukazy mimo DPH (oddělené od základu DPH a bez dvojího započítání v přehledech/statistikách), pouze automatické Z-uzávěrky, DB připravena na Ingenico IFSF (`payment_attempts`, karetní sloupce v `receipts`) i QR platby (`bank_transfer`, `order_id`).
- Off-site zálohy kódu: soukromý GitHub repozitář `git@github.com:chlubna/Pokladna.git` (včetně `AGENTS.md`, `docs/`, `static/fonts/InterVariable.ttf`, `.agents/skills/pokladna-ops/SKILL.md`, `deploy/nosleep.conf`, `deploy/apt-packages.txt`, systemd jednotek a `udev` pravidla).
- Off-site zálohy DB a certifikátů: komprimované `.db.gz` s `PRAGMA quick_check` + `rclone` (`gdrive:Pokladna-Backups/` + `gdrive:Pokladna-Backups/eet/`, vlastní Google Cloud OAuth klient z projektu `rclone-zalohy`, stav *In production*, `scope = drive` — bez 7denní expirace a bez rate-limitu sdíleného `client_id`, aktualizováno 2026-12-19, retence DB 90 dní) napojený do `scripts/backup_db.py` a `pokladna-backup.service`. Stejný `rclone.conf` je lokálně na Windows PC v `scratch/home-assistant/.rclone/`.
- Bezpečnost & Kiosk: whitelist `printer_device`, validace `eet_id_jednotky`, PIN rate-limit (5 pokusů / 30 s), půlnoční aktualizace `state.today`, hybridní offline svátky (`pokladna/namedays.py`), firewall `ufw` (Tailscale + LAN SSH/HTTP 80 + Avahi mDNS 5353/udp).
- Online objednávky (PoC / `β Objednávky`): veřejný web `https://pokladna.chlubna.workers.dev` (Cloudflare Workers + D1 `kvetinarstvi-orders`, auto-deploy z GitHubu přes `wrangler.jsonc`), modul v POS (pull sync, gong, upozornění přes hodiny ve spořiči, přijetí/odmítnutí s e-mailem, tisk lístku do dílny, 1-klik namarkování), ověřený Cloudflare MCP plugin (`chlubna@gmail.com`).
- Čistý start lokální DB & router v obchodě: `scripts/reset_for_production.py --yes-wipe-test-data` proveden 2026-12-17; Netgear R6400v2 dokončen 2026-12-18 (LAN `192.168.77.0/24`, `remote_management=0`, DHCP rezervace `POKLADNA` `192.168.77.50` a `Redmi-Pad-SE` `192.168.77.3`, zálohy `.cfg`, WISP API failover).

**Zbývá až těsně před ostrým provozem v květinářství:**
1. **Vyčistit frontu testovacích online objednávek v Cloudflare D1** (`kvetinarstvi-orders`: `DELETE FROM orders;` a vynulovat čítač objednávek v `sqlite_sequence` / `orders_seq`, pokud existuje — ještě **před** spuštěním `pokladna.service`, jinak je `orders_sync.py` stáhne zpět do pokladny).
2. Až dorazí nový platební terminál, nastavit mu statickou DHCP rezervaci na routeru (současný `81799919` běží na dynamickém DHCP `192.168.77.9`).
3. Před 1. 1. 2027 zapnout v *Nastavení* ostré odesílání EET 2.0 (`eet_enabled=1`).

**Ve frontě / budoucí rozšíření (viz `TODO_ZITRA.md`):**
- Obousměrná integrace platebního terminálu **Ingenico Desk/3200 (Fio banka, IFSF)** — kompletní zadání v `docs/ingenico-ifsf-zadani.md`.
- Rozšíření online objednávek z PoC do ostré verze (vlastní fotky, časové sloty, přesná rozvozová pásma v okolí Nové Paky, vlastní doména / SMTP, 1-klik WhatsApp).
- **Kamera před výlohou (`TP-Link VIGI C340-W`, plánovaná DHCP rezervace `192.168.77.51`):** ověřený lokální prototyp v `.local-test/camera/` (režim chodba `1440×2560` H.264, ONVIF `PeopleDetector`, 5s kruhový pre-roll buffer, 0-Kč lokální diff PŘED vs. PO s `diff_debug.jpg`); zbývá lokální VLM test (`Gemini Flash`) a pak integrace do `POKLADNA` — podrobnosti v `docs/kamera-vigi-navrh.md`.
