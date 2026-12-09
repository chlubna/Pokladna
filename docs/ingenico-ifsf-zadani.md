# Zadání: Obousměrná integrace platebního terminálu Ingenico Desk/3200 (protokol IFSF)

> **Stav:** Ve frontě (čeká na dodání nového terminálu od Fio banky).

## 1. Cíl a kontext změny

- **Důvod změny:** Přechod od ČSOB (starý neintegrovatelný terminál PVTY9013) k **Fio bance**, která dodá pevný terminál **Ingenico Desk/3200** s podporou lokálního síťového rozhraní **Ingenico IFSF** bez nutnosti bankovní certifikace.
- **Hlavní přínos v pokladně:**
  - **Automatické předání částky:** Obsluha nemusí ručně přepisovat částku z pokladny na terminál.
  - **Sjednocená účtenka:** Terminál nebude tisknout samostatný papírový lístek – pokladna přijme výsledek autorizace z terminálu, uloží jej k dokladu a vytiskne platební údaje přímo na jedné pokladní účtence z termotiskárny (Epson TM-T88V).

## 2. Cílová architektura a komunikační model

- **Hardware a síť:** Pevný terminál Ingenico Desk/3200 připojený v lokální síti (Ethernet / LAN) se statickou IP adresou (nebo DHCP rezervací) a povoleným ECR/IFSF režimem.
- **Protokol:** Ingenico IFSF (TCP/IP klient–server).
  - **Pokladna** = TCP klient (iniciuje spojení a posílá požadavek na platbu).
  - **Terminál** = TCP server (naslouchá na nakonfigurovaném portu, provede transakci a vrací odpověď v rámci otevřené relace).
- **Poznámka k chování terminálu:** Terminál sám od sebe po rozpadu TCP spojení odpověď aktivně nedoposílá. Při ztrátě spojení mezi terminálem a pokladnou se schválená platba nestornuje (automatický reversal dělá terminál pouze při výpadku spojení mezi terminálem a bankou).

## 3. Požadovaný průběh platby (Happy Path)

1. Obsluha uzavře košík / účtenku a zvolí platbu **Kartou**.
2. Pokladna vygeneruje unikátní ID platebního pokusu (`payment_attempt_id`), uloží záznam do DB ve stavu `PENDING` a odešle přes IFSF požadavek s částkou, měnou (`CZK`) a referencí dokladu.
3. Pokladna zobrazí obsluze čekací dialog (*„Čekám na dokončení platby na terminálu…“*) s možností řízeného zrušení.
4. Terminál převezme interakci se zákazníkem, provede autorizaci a vrátí odpověď do pokladny:
   - **Schváleno (`APPROVED`):** Pokladna uloží strukturované údaje i surovou odpověď (raw log), uzavře účtenku jako zaplacenou kartou a vytiskne jednu sjednocenou účtenku (včetně autorizačního kódu, ID transakce/terminálu, případně maskovaného čísla a typu karty).
   - **Zamítnuto (`DECLINED`):** Pokladna uloží důvod / návratový kód do logu, účtenku neuzavře a nabídne opakování platby kartou nebo přepnutí na hotovost. (Samostatný zamítající lístek se standardně netiskne, pokud si to obsluha nevyžádá pro řešení sporu.)

## 4. Kritické stavy a odolnost (Corner Cases)

Implementace musí zabránit ztrátě dat o platbě i dvojímu stržení peněz při výpadku sítě nebo pádu aplikace:

- **Persistence před odesláním (Idempotence):**
  - Záznam o platebním pokusu se musí zapsat do databáze před otevřením socketu / odesláním IFSF zprávy.
  - Každý pokus musí mít vlastní identifikátor navázaný na konkrétní doklad.
- **Stavový automat platebního pokusu:**
  - `CREATED` → `PENDING` (odesláno na terminál) → finální stavy `APPROVED` | `DECLINED` | `CANCELLED` | `UNVERIFIED` (neověřeno).
- **Ošetření timeoutu a rozpadu spojení (`UNVERIFIED`):**
  - Pokud vyprší timeout nebo spadne TCP spojení během čekání na odpověď, pokladna nesmí pokus automaticky označit jako `DECLINED` a hned nabídnout nové pípnutí.
  - Pokus přejde do stavu `UNVERIFIED`:
    - Pokladna se nejprve pokusí o automatické recovery přes IFSF dotaz na stav poslední transakce (opakování poslední odpovědi z terminálu dle ID požadavku).
    - Pokud recovery selže nebo není dostupné, UI zobrazí obsluze varování s instrukcí zkontrolovat poslední transakci přímo na terminálu a nabídne ruční dopotvrzení (se zadáním autorizačního kódu z terminálu) nebo označení za neprovedené.
- **Kompletní auditní logování:**
  - Ukládat jak parsovaná pole pro účtenku, tak kompletní surovou (`raw`) zprávu z terminálu včetně časových razítek a návratových kódů pro snadné ladění i případné reklamace.
- **Storno dokladu zaplaceného kartou (volba způsobu vrácení):**
  - Při stornu dokladu zaplaceného kartou nabídne pokladna obsluze jasnou volbu: **Vrátit na kartu přes terminál (IFSF `REFUND` / `REVERSAL`)** nebo **Vrátit hotově** (s uložením zvoleného způsobu vrácení do storno dokladu a auditního logu).
- **Asynchronní provedení na backendu:**
  - Komunikace přes TCP/IFSF nesmí běžet uvnitř blokujícího HTTP požadavku z tabletu (zákazník může kartu přikládat 20–50 s). Backend založí `payment_attempt`, vrátí `attempt_id` a relaci s terminálem dokončí na pozadí; tablet pouze sleduje stav přes polling. Finální neměnný záznam v `receipts` vznikne až po přechodu do `APPROVED` (v jedné transakci).

## 5. Navrhovaný postup implementace (fáze)

- **Fáze 1 – Abstrakce a mock terminálu:** Oddělit platební vrstvu v pokladně za čisté rozhraní (`PaymentTerminalInterface`) a vytvořit simulátor/mock IFSF serveru pro otestování všech stavů (`APPROVED`, `DECLINED`, `TIMEOUT`, rozpad spojení uprostřed transakce, recovery dotaz).
- **Fáze 2 – Databázová vrstva a stavový automat:** Doplnit tabulku platebních pokusů, raw logování a UI toky pro stav `UNVERIFIED` + úpravu šablony tisku účtenky o karetní blok.
- **Fáze 3 – Napojení na reálný hardware:** Po dodání terminálu Ingenico Desk/3200 od Fio banky ověřit konkrétní dialekt IFSF zpráv a dostupná pole v odpovědi na testovací transakci (1 Kč) a zapnout v terminálu potlačení tisku duplicitního lístku.
