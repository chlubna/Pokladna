#!/bin/sh
# WISP failover skript pro Netgear R6400v2 (FreshTomato 2026.5 K26ARM).
# BEZ HESEL A BEZ TOKENU — ctou se za behu z NVRAM / z API pokladny.
#
# Instalace na FreshTomato:
#   1) Nastavte v NVRAM jednou (a ulozte `nvram commit`):
#        nvram set wisp_api_token="<STEJNY_TOKEN_JAKO_V_SQLITE_wisp_router_token>"
#        nvram set wisp_shop_ssid="<primarni>"   wisp_shop_psk="<heslo>"
#        nvram set wisp_backup_ssid="<zaloha1>"  wisp_backup_psk="<heslo>"
#        nvram set wisp_home_ssid="<zaloha2>"    wisp_home_psk="<heslo>"
#   2) V `Administration -> Scripts -> Init` (`script_init`) zapiste tento soubor
#      do `/tmp/wisp_autoswitch.sh`, nastavte `chmod +x` a pridejte cron:
#        cru d wisp_check 2>/dev/null
#        cru a wisp_check "*/2 * * * * /tmp/wisp_autoswitch.sh"
#
# POZOR: Skript zamerne NIKDY nevola `nvram commit` (prepina jen v RAM),
# aby se neopotrebovavala flash pamet a po restartu router vzdy nabehl na primarni AP.
#
# Portovani na jiny router (OpenWrt, MikroTik, ...):
#   Staci prepsat jen 3 funkce nize: `scan_ssids`, `switch_to` a ziskani `CUR`.
#   API kontrakt: GET http://192.168.77.50/api/router/wisp-list
#     Header: Authorization: Bearer <token>
#     Povolena zdrojova IP: 192.168.77.1 (v pokladna/main.py)
#     Vystup: prosty text, radky `SSID<TAB>HESLO` v poradi priority 1..4.

LOCK="/tmp/wisp_autoswitch.lock"
FAIL_FILE="/tmp/wisp_fail_count"
PROBE_FILE="/tmp/wisp_last_probe"
LIST_FILE="/tmp/wisp_ap_list"
API_URL="http://192.168.77.50/api/router/wisp-list"
PROBE_INTERVAL=1800
TAB="$(printf '\t')"

if [ -f "$LOCK" ]; then
  OLD_PID=$(cat "$LOCK" 2>/dev/null)
  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    exit 0
  fi
fi
echo $$ > "$LOCK"
trap 'rm -f "$LOCK"' EXIT

UP=$(cut -d. -f1 /proc/uptime 2>/dev/null)
[ -n "$UP" ] && [ "$UP" -lt 60 ] && exit 0

has_net() {
  ping -c 1 -W 2 1.1.1.1 >/dev/null 2>&1 || ping -c 1 -W 2 8.8.8.8 >/dev/null 2>&1
}

fetch_ap_list() {
  API_TOK=$(nvram get wisp_api_token)
  if [ -n "$API_TOK" ]; then
    if curl -fsS --max-time 3 -H "Authorization: Bearer $API_TOK" "$API_URL" -o "$LIST_FILE.new" 2>/dev/null; then
      if grep -q "$TAB" "$LIST_FILE.new" 2>/dev/null; then
        mv "$LIST_FILE.new" "$LIST_FILE"
      else
        rm -f "$LIST_FILE.new"
      fi
    else
      rm -f "$LIST_FILE.new"
    fi
  fi
  if [ ! -s "$LIST_FILE" ]; then
    : > "$LIST_FILE"
    S1=$(nvram get wisp_shop_ssid); P1=$(nvram get wisp_shop_psk)
    S2=$(nvram get wisp_backup_ssid); P2=$(nvram get wisp_backup_psk)
    S3=$(nvram get wisp_home_ssid); P3=$(nvram get wisp_home_psk)
    [ -n "$S1" ] && [ -n "$P1" ] && printf '%s\t%s\n' "$S1" "$P1" >> "$LIST_FILE"
    [ -n "$S2" ] && [ -n "$P2" ] && printf '%s\t%s\n' "$S2" "$P2" >> "$LIST_FILE"
    [ -n "$S3" ] && [ -n "$P3" ] && printf '%s\t%s\n' "$S3" "$P3" >> "$LIST_FILE"
  fi
}

scan_ssids() {
  wl -i eth1 scan >/dev/null 2>&1
  sleep 4
  SC=$(wl -i eth1 scanresults 2>/dev/null)
}

ssid_visible() {
  [ -n "$1" ] && echo "$SC" | grep -qF "SSID: \"$1\""
}

find_best_visible_ap() {
  EXCL="$1"
  FOUND_SSID=""
  FOUND_PSK=""
  while IFS="$TAB" read -r L_SSID L_PSK; do
    [ -z "$L_SSID" ] || [ -z "$L_PSK" ] && continue
    [ -n "$EXCL" ] && [ "$L_SSID" = "$EXCL" ] && continue
    if ssid_visible "$L_SSID"; then
      FOUND_SSID="$L_SSID"
      FOUND_PSK="$L_PSK"
      break
    fi
  done < "$LIST_FILE"
}

# Prepina POUZE v RAM (bez zapisu do flash), po restartu nabehne na primarni AP.
switch_to() {
  T_SSID="$1"
  T_PSK="$2"
  logger -t wisp_autoswitch "Switching WISP to $T_SSID (RAM only)"
  nvram set wl0_ssid="$T_SSID"
  nvram set wl0_wpa_psk="$T_PSK"
  nvram set wl0_security_mode="wpa2_personal"
  nvram set wl0_crypto="aes"
  nvram set wl0_channel="0"
  service wireless restart >/dev/null 2>&1
  sleep 5
  service wan restart >/dev/null 2>&1
}

fetch_ap_list
P_SSID=""
P_PSK=""
IFS="$TAB" read -r P_SSID P_PSK < "$LIST_FILE" 2>/dev/null || true
[ -z "$P_SSID" ] && exit 0

CUR=$(nvram get wl0_ssid)

# --- REZIM 1: Jsme na primarni siti ---
if [ "$CUR" = "$P_SSID" ]; then
  if has_net; then
    echo 0 > "$FAIL_FILE"
    rm -f "$PROBE_FILE"
    exit 0
  fi

  FAILS=$(cat "$FAIL_FILE" 2>/dev/null)
  [ -z "$FAILS" ] && FAILS=0
  FAILS=$((FAILS + 1))
  echo "$FAILS" > "$FAIL_FILE"

  if [ "$FAILS" -lt 2 ]; then
    logger -t wisp_autoswitch "Primary $CUR ping failed ($FAILS/2), waiting"
    exit 0
  fi

  scan_ssids
  find_best_visible_ap "$P_SSID"
  if [ -n "$FOUND_SSID" ]; then
    switch_to "$FOUND_SSID" "$FOUND_PSK"
    echo 0 > "$FAIL_FILE"
    echo "$UP" > "$PROBE_FILE"
  elif [ "$FAILS" -eq 2 ] || [ $((FAILS % 15)) -eq 0 ]; then
    logger -t wisp_autoswitch "Primary $CUR offline, no backup SSID visible, staying put"
  fi
  exit 0
fi

# --- REZIM 2: Jsme na zalozni siti ---
CUR_PSK=$(nvram get wl0_wpa_psk)

if ! has_net; then
  scan_ssids
  find_best_visible_ap "$CUR"
  if [ -n "$FOUND_SSID" ]; then
    switch_to "$FOUND_SSID" "$FOUND_PSK"
    echo 0 > "$FAIL_FILE"
    if [ "$FOUND_SSID" = "$P_SSID" ]; then
      rm -f "$PROBE_FILE"
    else
      echo "$UP" > "$PROBE_FILE"
    fi
  elif ! ssid_visible "$CUR"; then
    switch_to "$P_SSID" "$P_PSK"
    echo 0 > "$FAIL_FILE"
    rm -f "$PROBE_FILE"
  else
    logger -t wisp_autoswitch "Backup $CUR has no net, no alternative visible, staying put"
  fi
  exit 0
fi

echo 0 > "$FAIL_FILE"
LAST_PROBE=$(cat "$PROBE_FILE" 2>/dev/null)
if [ -z "$LAST_PROBE" ]; then
  echo "$UP" > "$PROBE_FILE"
  exit 0
fi

if [ $((UP - LAST_PROBE)) -lt "$PROBE_INTERVAL" ]; then
  exit 0
fi

echo "$UP" > "$PROBE_FILE"
scan_ssids
if ! ssid_visible "$P_SSID"; then
  logger -t wisp_autoswitch "30m check: primary $P_SSID not visible, staying on $CUR"
  exit 0
fi

logger -t wisp_autoswitch "30m check: probing primary $P_SSID"
switch_to "$P_SSID" "$P_PSK"

I=0
OK=0
while [ "$I" -lt 10 ]; do
  sleep 2
  if has_net; then
    OK=1
    break
  fi
  I=$((I + 1))
done

if [ "$OK" -eq 1 ]; then
  logger -t wisp_autoswitch "Primary $P_SSID is back online!"
  echo 0 > "$FAIL_FILE"
  rm -f "$PROBE_FILE"
else
  logger -t wisp_autoswitch "Primary $P_SSID still offline, returning to $CUR"
  switch_to "$CUR" "$CUR_PSK"
  echo "$(cut -d. -f1 /proc/uptime 2>/dev/null)" > "$PROBE_FILE"
fi
