#!/usr/bin/env bash
# fwknop-server-setup.sh
#
# Sets up fwknopd (fwknop Single Packet Authorization) on a Debian/Ubuntu server and restricts the
# SSH port - only the SSH port:
#   - sessions already open, addresses that send a valid knock and, if you choose one, a trusted
#     address may connect to SSH; every other connection to the SSH port is dropped;
#   - every other port and protocol is left exactly as it is.
# Works with any fwknop client, for example Pi Pilot (the server's fwknop... settings) or the
# fwknop command-line client.
#
# Run as root:   sudo bash fwknop-server-setup.sh                (sets it up; when it already is, changes
#                                                                 nothing and offers the client settings)
#                sudo bash fwknop-server-setup.sh --show-qr      (client settings as a QR code)
#                sudo bash fwknop-server-setup.sh --show-text    (client settings as text to copy)
#                sudo bash fwknop-server-setup.sh --clear-ip     (removes the trusted address: from then
#                                                                 on every new SSH connection must knock)
#                sudo bash fwknop-server-setup.sh --reconfigure  (sets it up again, keeping the keys)
#                sudo bash fwknop-server-setup.sh --new-keys     (sets it up again with new keys)
#
# Safety: nothing changes until you type "yes", and a change to the SSH rule undoes itself after
# 5 minutes unless you confirm that a new SSH login still works.
#
# Undo:  systemctl disable --now spa-ssh-firewall    (the SSH rule)
#        systemctl disable --now fwknop-server        (fwknopd)

set -euo pipefail

UNIT=spa-ssh-firewall
HELPER=/usr/local/sbin/$UNIT
DEFAULTS=/etc/default/$UNIT
ROLLBACK=spa-ssh-rollback
ROLLBACK_SECS=300
CHAIN=SPA_SSH
ACCESS=/etc/fwknop/access.conf
FWCONF=/etc/fwknop/fwknopd.conf
SPA_PORT=62201
MARK="# Written by fwknop-server-setup.sh"

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  [ok] %s\n' "$*"; }
warn() { printf '  [!!] %s\n' "$*"; }
die()  { printf '\n[stopped] %s\n' "$*" >&2; exit 1; }
confirm() { local a=""; read -r -p "  $1 [type yes]: " a || true; [[ $a == yes ]]; }

USAGE="options: --show-qr, --show-text, --clear-ip, --reconfigure, --new-keys"
NEW_KEYS=0 RECONFIGURE=0 SHOW_QR=0 SHOW_TEXT=0 CLEAR_IP=0
case "${1:-}" in
    "") ;;
    --new-keys | -new-keys) NEW_KEYS=1; RECONFIGURE=1 ;;
    --reconfigure | -reconfigure) RECONFIGURE=1 ;;
    --show-qr | -show-qr | --qr | -qr) SHOW_QR=1 ;;
    --show-text | -show-text | --text | -text | --show-keys | -show-keys) SHOW_TEXT=1 ;;
    --clear-ip | -clear-ip | --clearip | -clearip) CLEAR_IP=1 ;;
    -h | --help | -help) sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $1 ($USAGE)" ;;
esac
(( $# <= 1 )) || die "Use one option at a time."

[[ $EUID -eq 0 ]] || die "Run it as root: sudo bash $0${1:+ $1}"
command -v apt-get >/dev/null || die "This script is for Debian/Ubuntu (apt)."
command -v systemctl >/dev/null || die "This script needs systemd."

# fwknopd's systemd service: its name differs between releases (empty when it isn't installed).
find_svc() {
    local s
    for s in fwknop-server fwknopd; do
        if [[ -n $(systemctl list-unit-files --no-legend "$s.service" 2>/dev/null || true) ]]; then
            echo "$s"; return 0
        fi
    done
}

# show_qr KEY HMAC: both keys in one code, the format fwknop clients scan (installs qrencode if needed).
show_qr() {
    if ! command -v qrencode >/dev/null; then
        echo "  Installing qrencode to draw the code..."
        apt-get install -y -q qrencode >/dev/null || die "Couldn't install qrencode."
    fi
    printf '\n  Both keys in one code. In Pi Pilot: the server'"'"'s fwknop... settings > paste or drop a\n'
    printf '  screenshot of this code; other fwknop clients: their scan button.\n'
    printf 'KEY_BASE64 %s\nHMAC_KEY_BASE64 %s\n' "$1" "$2" | qrencode -t ansiutf8
    printf '  Show it again later:  sudo bash %s --show-qr   (as text: --show-text)\n' "$0"
}

# show_text KEY HMAC: the same client settings as text. The block can be pasted as it is into Pi
# Pilot's fwknop box, or into a [stanza] of ~/.fwknoprc for the fwknop command-line client.
show_text() {
    cat <<EOF

  fwknop client settings (secret: anyone with these keys can open SSH for their address)

    Port (UDP)          $SPA_PORT
    Encryption Key      $1
    HMAC Key            $2
    Keys Are Base64     yes
    Opens               tcp/$(ssh_port_now)

  The same as text to copy (Pi Pilot: paste it into the server's fwknop... box;
  fwknop command line: put it under a [stanza] in ~/.fwknoprc with SPA_SERVER set to this server):

KEY_BASE64          $1
HMAC_KEY_BASE64     $2
USE_HMAC            Y
SPA_SERVER_PORT     $SPA_PORT
SPA_SERVER_PROTO    udp
ACCESS              tcp/$(ssh_port_now)

  Show it again later:  sudo bash $0 --show-text   (as a QR code: --show-qr)
EOF
}

# The SSH port this script restricts: from its settings when it has run, else what sshd listens on.
ssh_port_now() {
    local p=""
    if [[ -f $DEFAULTS ]]; then p=$( (. "$DEFAULTS"; echo "${SSH_PORT:-}") 2>/dev/null || true); fi
    if [[ -z $p ]]; then p=$(sshd -T 2>/dev/null | awk '$1 == "port" { print $2; exit }' || true); fi
    echo "${p:-22}"
}

# The trusted addresses in the SSH rule's settings ("" when none, or when it isn't set up).
trusted_now() {
    [[ -f $DEFAULTS ]] || return 0
    ( . "$DEFAULTS"; printf '%s' "${TRUSTED_V4:-}${TRUSTED_V6:+${TRUSTED_V4:+, }$TRUSTED_V6}" ) 2>/dev/null || true
}

# The keys of an earlier run (empty when this script hasn't set fwknopd up), and whether its SSH rule
# is in place: both means it's already set up.
OLD_KEY="" OLD_HMAC=""
if [[ -f $ACCESS && $(head -n 1 "$ACCESS") == "$MARK"* ]]; then
    OLD_KEY=$(awk '$1 == "KEY_BASE64" { print $2 }' "$ACCESS")
    OLD_HMAC=$(awk '$1 == "HMAC_KEY_BASE64" { print $2 }' "$ACCESS")
fi
configured=0
if [[ -n $OLD_KEY && -n $OLD_HMAC ]] && systemctl is-enabled --quiet "$UNIT" 2>/dev/null; then configured=1; fi

if (( SHOW_QR || SHOW_TEXT )); then
    [[ -n $OLD_KEY && -n $OLD_HMAC ]] || die "This server isn't set up by this script yet (no keys in $ACCESS). Run it without options first."
    if (( SHOW_QR )); then show_qr "$OLD_KEY" "$OLD_HMAC"; else show_text "$OLD_KEY" "$OLD_HMAC"; fi
    exit 0
fi

# IPv4 address, or address/bits with 8 to 32 bits.
valid_v4() {
    [[ $1 =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})(/([0-9]{1,2}))?$ ]] || return 1
    local i bits=${BASH_REMATCH[6]:-32}
    for i in 1 2 3 4; do (( 10#${BASH_REMATCH[$i]} <= 255 )) || return 1; done
    (( 10#$bits >= 8 && 10#$bits <= 32 ))
}

ip2int() {
    local a b c d
    IFS=. read -r a b c d <<<"$1"
    echo $(( (10#$a << 24) | (10#$b << 16) | (10#$c << 8) | 10#$d ))
}

# inside ADDRESS NET[/bits]
inside() {
    local net=${2%/*} bits=32 mask
    if [[ $2 == */* ]]; then bits=${2#*/}; fi
    mask=$(( (0xFFFFFFFF << (32 - 10#$bits)) & 0xFFFFFFFF ))
    (( ($(ip2int "$1") & mask) == ($(ip2int "$net") & mask) ))
}

# The address this SSH session comes from ("" when it can't be told).
client=${SSH_CONNECTION:-}
client=${client%% *}
if ! valid_v4 "$client"; then
    client=$(who -m 2>/dev/null | sed -n 's/.*(\([^)]*\)).*/\1/p' || true)
    if ! valid_v4 "$client"; then client=""; fi
fi

# stop_rollback: cancels the safety timer.
stop_rollback() {
    systemctl stop "$ROLLBACK.timer" "$ROLLBACK.service" >/dev/null 2>&1 || true
    systemctl reset-failed "$ROLLBACK.timer" "$ROLLBACK.service" >/dev/null 2>&1 || true
}

# knock_hint: how to test a new login when it needs a knock.
knock_hint() {
    cat <<EOF
  Now, from your computer, send a knock and then SSH in a NEW terminal within 30 seconds:
    - Pi Pilot knocks by itself: App Settings > Servers > the server's menu > Reconnect Now;
    - fwknop command line: fwknop -n <stanza>  and then  ssh ... as usual.
EOF
}

# ---------------------------------------------------------------------------------------------
# --clear-ip: drop the trusted address from an existing setup (this script's, old or new).
if (( CLEAR_IP )); then
    [[ -f $DEFAULTS ]] && systemctl is-enabled --quiet "$UNIT" 2>/dev/null \
        || die "The SSH rule ($UNIT) isn't set up on this server, so there's no trusted address to clear. Run it without options to set it up."
    now=$(trusted_now)
    if [[ -z $now ]]; then
        ok "No trusted address: every new SSH connection already has to knock. Nothing was changed."
        exit 0
    fi
    [[ -n $OLD_KEY && -n $OLD_HMAC ]] || warn "No fwknop keys from this script in $ACCESS: make sure your client can knock before you go on."
    SVC=$(find_svc)
    if [[ -z $SVC ]] || ! systemctl is-active --quiet "$SVC"; then
        die "fwknopd isn't running, so nobody could knock after this. Nothing was changed. Start it first: systemctl start ${SVC:-fwknop-server}"
    fi

    say "Clear the trusted address"
    echo "  Trusted now (SSH without knocking): $now"
    echo "  After this, every NEW SSH connection has to knock first. Sessions already open, like this one,"
    echo "  stay up. The change undoes itself after $((ROLLBACK_SECS / 60)) minutes unless you confirm a knocked login works."
    if [[ -n $client ]]; then
        v4=$( (. "$DEFAULTS"; echo "${TRUSTED_V4:-}") 2>/dev/null || true)
        if [[ -n $v4 ]] && inside "$client" "$v4"; then
            warn "You're connected from $client, which is trusted now: new logins from here will need a knock."
        fi
    fi
    confirm "Clear it?" || die "Nothing was changed."

    BAK="$DEFAULTS.bak-$(date -u +%Y%m%d-%H%M%S)"
    cp -p "$DEFAULTS" "$BAK"
    # Only the two TRUSTED lines change; SSH_PORT and anything else in the file stay as they are.
    sed -i -E 's/^[[:space:]]*TRUSTED_V4=.*/TRUSTED_V4=""/; s/^[[:space:]]*TRUSTED_V6=.*/TRUSTED_V6=""/' "$DEFAULTS"
    grep -q '^TRUSTED_V4=' "$DEFAULTS" || echo 'TRUSTED_V4=""' >>"$DEFAULTS"
    grep -q '^TRUSTED_V6=' "$DEFAULTS" || echo 'TRUSTED_V6=""' >>"$DEFAULTS"

    # The safety net: puts the trusted address back unless it is cancelled below.
    stop_rollback
    systemd-run --quiet --unit="$ROLLBACK" --on-active="$ROLLBACK_SECS" \
        /bin/sh -c "cp -p '$BAK' '$DEFAULTS' && systemctl restart '$UNIT'"

    restore() { cp -p "$BAK" "$DEFAULTS"; systemctl restart "$UNIT" || true; stop_rollback; }
    if ! systemctl restart "$UNIT"; then
        restore
        die "Couldn't apply the change, so the trusted address was put back."
    fi
    ok "Trusted address removed; SSH rule now:"
    "$HELPER" status | sed 's/^/    /'
    echo
    knock_hint
    echo "    - It logs in: come back here and type yes."
    echo "    - It doesn't, or there's no answer within $((ROLLBACK_SECS / 60)) minutes: the trusted address comes back."
    ans=""
    read -r -t $((ROLLBACK_SECS - 15)) -p "  Did the knocked login work? [type yes]: " ans || true
    if [[ $ans != yes ]]; then
        restore
        die "Put the trusted address back ($now); SSH is as before. Check the client's fwknop settings (--show-text) and run this again."
    fi
    stop_rollback
    ok "Done: SSH on port $(ssh_port_now) is open to sessions already open and addresses that knock (kept after reboots)."
    echo "  The old settings are saved in $BAK"
    echo "  To trust an address again: edit $DEFAULTS, then: systemctl restart $UNIT"
    exit 0
fi

if (( configured && ! RECONFIGURE )); then
    say "Already set up (nothing will be changed)"
    SVC=$(find_svc)
    if [[ -n $SVC ]] && systemctl is-active --quiet "$SVC"; then ok "fwknopd ($SVC) is running"; else warn "fwknopd isn't running"; fi
    if systemctl is-active --quiet "$UNIT"; then ok "SSH port rule ($UNIT) is on"; else warn "SSH port rule ($UNIT) is enabled but not on"; fi
    now=$(trusted_now)
    ok "SSH port $(ssh_port_now) open to: sessions already open, ${now:+$now (trusted, no knock), }and addresses that knock"
    if [[ -n $now ]]; then echo "       Knock only from now on:  sudo bash $0 --clear-ip"; fi
    echo
    echo "  fwknop client: UDP port $SPA_PORT, base64 keys. The keys:  sudo bash $0 --show-text"
    ans=""
    read -r -p "  Show the client settings now? [t = text, q = QR code, Enter = no]: " ans || true
    case $ans in
        [tT]*) show_text "$OLD_KEY" "$OLD_HMAC" ;;
        [qQyY]*) show_qr "$OLD_KEY" "$OLD_HMAC" ;;
    esac
    cat <<EOF

  Nothing was changed. To set it up again:
    sudo bash $0 --reconfigure   (same keys: clients already set up keep working)
    sudo bash $0 --new-keys      (new keys: every client needs the new settings)
EOF
    exit 0
fi

# check_input TOOL: can the INPUT chain of this iptables back-end get in the way?
#   - the policy must be ACCEPT, and no rule may drop, reject or jump to another chain
#     (rules from an earlier run of this script, from fwknopd and from fail2ban are fine);
#   - rules that only accept are harmless, except on the back-end this script uses (plain
#     iptables/ip6tables): there an accept that could match SSH would let it in before our rule.
#     Accepts limited to UDP, ICMP or loopback can't, so they're fine everywhere.
check_input() {
    local t=$1 out line bad=0 other=0 notes=0
    if [[ $t == *-legacy ]]; then other=1; fi
    if ! command -v "$t" >/dev/null; then ok "$t: not installed, so no rules"; return 0; fi
    if ! out=$("$t" -w -S INPUT 2>&1); then
        if [[ $t != iptables ]]; then ok "$t: not usable here (skipped)"; return 0; fi
        warn "iptables doesn't work: $out"
        return 1
    fi
    while IFS= read -r line; do
        case $line in
            # Notes such as "# Warning: iptables-legacy tables present" (Docker hosts): the legacy
            # tables are checked separately below.
            "#"*) ;;
            "-P INPUT ACCEPT" | "") ;;
            "-P INPUT "*) warn "$t: INPUT policy is ${line##* }"; bad=1 ;;
            *"-j $CHAIN" | *"-j FWKNOP_INPUT" | *"-j f2b-"*) ;;
            *"-j ACCEPT" | *"-j LOG"* | *"-j RETURN")
                if [[ $other == 1 || $line == *"-j LOG"* || $line == *"-p udp "* || $line == *"-p icmp"* \
                      || $line == *"-i lo "* ]]; then
                    ok "$t: $line (only lets traffic in; fine)"; notes=1
                else
                    warn "$t: $line (could let SSH in before the new rule)"; bad=1
                fi
                ;;
            *) warn "$t: $line"; bad=1 ;;
        esac
    done <<<"$out"
    if (( bad == 0 && notes == 0 )); then ok "$t: no INPUT rules, policy ACCEPT"; fi
    return $bad
}

# ---------------------------------------------------------------------------------------------
say "1/6  Looking for an existing firewall (nothing is changed yet)"
conflict=0

ufw_status=""
if command -v ufw >/dev/null; then ufw_status=$(ufw status 2>/dev/null || true); fi
if [[ $ufw_status == *"Status: active"* ]]; then warn "ufw is active"; conflict=1; else ok "ufw: not active"; fi

if systemctl is-active --quiet firewalld 2>/dev/null; then
    warn "firewalld is running"; conflict=1
else
    ok "firewalld: not running"
fi

check_input iptables || conflict=1
check_input ip6tables || conflict=1
# Hosts with both iptables back-ends (e.g. Docker using iptables-legacy) filter with both, so the
# legacy INPUT chains must be open too. This script itself uses plain iptables, like fwknopd.
for t in iptables-legacy ip6tables-legacy; do
    if command -v "$t" >/dev/null && [[ $(readlink -f "$(command -v iptables)") != $(readlink -f "$(command -v "$t")") ]]; then
        check_input "$t" || conflict=1
    fi
done

if command -v nft >/dev/null; then
    tables=$(nft list tables 2>/dev/null || true)
    while read -r _ fam name; do
        if [[ -z ${name:-} ]]; then continue; fi
        case "$fam $name" in
            "ip filter" | "ip nat" | "ip mangle" | "ip raw" | "ip security") continue ;;
            "ip6 filter" | "ip6 nat" | "ip6 mangle" | "ip6 raw" | "ip6 security") continue ;;
        esac
        body=$(nft list table "$fam" "$name" 2>/dev/null || true)
        if [[ $body =~ (^|[[:space:]])(drop|reject)([[:space:]\;]|$) ]]; then
            warn "nftables table '$fam $name' drops or rejects traffic"; conflict=1
        else
            ok "nftables table '$fam $name' only accepts traffic (no effect here)"
        fi
    done <<<"$tables"
else
    ok "nftables: not installed"
fi

if (( conflict )); then
    die "A firewall is already active on this server, so nothing was changed. Send the lines marked [!!]."
fi

SSH_PORT=22
ports=$(sshd -T 2>/dev/null | awk '$1 == "port" { print $2 }' || true)
if [[ -n $ports ]]; then SSH_PORT=$(head -n 1 <<<"$ports"); fi
if (( $(wc -l <<<"$ports") > 1 )); then warn "sshd listens on several ports; only port $SSH_PORT is restricted."; fi
ok "SSH port: $SSH_PORT"

IFACE=$(ip -4 route show default 2>/dev/null | awk '{ for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit } }' || true)
[[ -n $IFACE ]] || die "Couldn't find the network interface of the default route."
ok "Public network interface: $IFACE"

# ---------------------------------------------------------------------------------------------
say "2/6  Trusted address (optional)"
echo "  Every new SSH connection has to knock first. Optionally one public IPv4 address (or an IPv4/CIDR"
echo "  range), e.g. your home connection, can skip the knock. Knock only is safer: a trusted address"
echo "  lets in anyone behind it, and if it changes hands so does your SSH port."
now=$(trusted_now)
if [[ -n $now ]]; then echo "  Trusted now: $now"; fi
if [[ -n $client ]]; then echo "  You're connected from $client."; fi

HOME_IP="" HOME_IP6=""
ans=""
read -r -p "  Knock only, or also trust an address? [Enter = knock only, t = trust an address]: " ans || true
if [[ $ans == [tT]* ]]; then
    while :; do
        HOME_IP=""
        read -r -p "  Trusted IPv4${client:+ [Enter for $client]}: " HOME_IP || die "No input."
        HOME_IP=${HOME_IP:-$client}
        if valid_v4 "$HOME_IP"; then break; fi
        warn "'$HOME_IP' isn't an address like 203.0.113.7 or a range like 203.0.113.0/24 (/8 to /32)."
    done
    if [[ -n $client ]] && ! inside "$client" "$HOME_IP"; then
        warn "You're connected from $client, which isn't in $HOME_IP: new SSH logins from here will need a knock."
        confirm "Use $HOME_IP anyway?" || die "Nothing was changed."
    fi

    read -r -p "  Trusted IPv6 range as well, e.g. 2001:db8:1:2::/64 (Enter for none): " HOME_IP6 || true
    if [[ -n $HOME_IP6 && ! $HOME_IP6 =~ ^[0-9A-Fa-f:]+(/[0-9]{1,3})?$ ]]; then
        die "'$HOME_IP6' isn't an IPv6 address or range. Nothing was changed."
    fi
    ok "Trusted (no knock): $HOME_IP${HOME_IP6:+, $HOME_IP6}"
else
    ok "Knock only: no address is trusted"
fi
TRUSTED_TXT="${HOME_IP:+$HOME_IP${HOME_IP6:+, $HOME_IP6} (trusted, no knock), }"

# ---------------------------------------------------------------------------------------------
say "3/6  Plan"
cat <<EOF
  - install fwknop-server (and iptables); keep the keys of an earlier run or make new ones
  - $ACCESS: a valid knock opens tcp/$SSH_PORT for 30 seconds to the address it came from
  - $FWCONF: fwknopd watches $IFACE for UDP $SPA_PORT
  - SSH port $SSH_PORT: allow sessions already open, ${TRUSTED_TXT}and knocked addresses;
    drop the rest (IPv4 and IPv6). No other port is touched.
  - the SSH rule removes itself after $((ROLLBACK_SECS / 60)) minutes unless you confirm a new login
EOF
confirm "Go ahead?" || die "Nothing was changed."

# ---------------------------------------------------------------------------------------------
say "4/6  Installing fwknop-server"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q fwknop-server iptables
command -v fwknopd >/dev/null || die "fwknopd didn't install."
[[ -f $FWCONF ]] || die "$FWCONF is missing after the install."
check_input iptables || die "iptables has unexpected INPUT rules now; nothing else was changed."

# ---------------------------------------------------------------------------------------------
say "5/6  fwknopd keys and settings"
KEY="" HMAC=""
if (( ! NEW_KEYS )); then KEY=$OLD_KEY; HMAC=$OLD_HMAC; fi
if [[ -n $KEY && -n $HMAC ]]; then
    ok "Keeping the keys from the earlier run (--new-keys makes new ones)"
else
    KEY=$(head -c 32 /dev/urandom | base64 -w 0)
    HMAC=$(head -c 64 /dev/urandom | base64 -w 0)
    ok "Made new keys"
fi

for f in "$ACCESS" "$FWCONF"; do
    if [[ -f $f && ! -f $f.orig ]]; then cp -p "$f" "$f.orig"; fi
done

install -m 600 /dev/null "$ACCESS"
cat >"$ACCESS" <<EOF
$MARK on $(date -u '+%Y-%m-%d %H:%M UTC'). The package's original is $ACCESS.orig
SOURCE              ANY
OPEN_PORTS          tcp/$SSH_PORT
KEY_BASE64          $KEY
HMAC_KEY_BASE64     $HMAC
FW_ACCESS_TIMEOUT   30
EOF
ok "$ACCESS written (readable by root only)"

sed -i -E '/^# Written by fwknop-server-setup\.sh/d; /^[[:space:]]*PCAP_INTF[[:space:]]/d' "$FWCONF"
printf '%s\nPCAP_INTF                   %s;\n' "$MARK" "$IFACE" >>"$FWCONF"
ok "$FWCONF: PCAP_INTF $IFACE"

if [[ -f /etc/default/fwknop-server ]]; then
    sed -i -E 's/^START_DAEMON=.*/START_DAEMON="yes"/' /etc/default/fwknop-server
fi

SVC=$(find_svc)
[[ -n $SVC ]] || die "fwknop-server is installed but has no systemd service. The SSH port wasn't changed."
systemctl enable "$SVC" >/dev/null 2>&1 || true
systemctl restart "$SVC" || true
sleep 2
if ! systemctl is-active --quiet "$SVC"; then
    journalctl -u "$SVC" -n 20 --no-pager || true
    die "fwknopd didn't start (log above). The SSH port wasn't changed."
fi
ok "fwknopd ($SVC) is running"

# ---------------------------------------------------------------------------------------------
say "6/6  SSH port rule"

cat >"$HELPER" <<'EOF'
#!/bin/sh
# Restricts the SSH port only. Written by fwknop-server-setup.sh; settings in /etc/default/spa-ssh-firewall.
#   start   loopback, sessions already open and the trusted address (if any) may connect; fwknopd's own
#           FWKNOP_INPUT rules (earlier in INPUT) let knocked addresses in; the rest is dropped
#   stop    removes these rules
#   status  shows them
. /etc/default/spa-ssh-firewall
CHAIN=SPA_SSH

clear_rules() {
    while "$1" -w -D INPUT -p tcp --dport "$SSH_PORT" -j "$CHAIN" 2>/dev/null; do :; done
    "$1" -w -F "$CHAIN" 2>/dev/null
    "$1" -w -X "$CHAIN" 2>/dev/null
    return 0
}

add_rules() {
    "$1" -w -N "$CHAIN" &&
        "$1" -w -A "$CHAIN" -i lo -j ACCEPT &&
        "$1" -w -A "$CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT &&
        { [ -z "$2" ] || "$1" -w -A "$CHAIN" -s "$2" -j ACCEPT; } &&
        "$1" -w -A "$CHAIN" -j DROP &&
        "$1" -w -A INPUT -p tcp --dport "$SSH_PORT" -j "$CHAIN"
}

has_v6() { ip6tables -w -S INPUT >/dev/null 2>&1; }

case "$1" in
start)
    clear_rules iptables
    if has_v6; then clear_rules ip6tables; fi
    if ! add_rules iptables "$TRUSTED_V4" || { has_v6 && ! add_rules ip6tables "$TRUSTED_V6"; }; then
        clear_rules iptables
        if has_v6; then clear_rules ip6tables; fi
        echo "spa-ssh-firewall: couldn't add the rules, so they were removed again" >&2
        exit 1
    fi
    ;;
stop)
    clear_rules iptables
    if has_v6; then clear_rules ip6tables; fi
    ;;
status)
    iptables -w -S "$CHAIN"
    if has_v6; then ip6tables -w -S "$CHAIN"; fi
    ;;
*)
    echo "usage: $0 start|stop|status" >&2
    exit 2
    ;;
esac
exit 0
EOF
chmod 755 "$HELPER"

cat >"$DEFAULTS" <<EOF
# Read by $HELPER. After editing: systemctl restart $UNIT
SSH_PORT=$SSH_PORT
TRUSTED_V4="$HOME_IP"
TRUSTED_V6="$HOME_IP6"
EOF

cat >"/etc/systemd/system/$UNIT.service" <<EOF
[Unit]
Description=SSH port: fwknop knocks (and an optional trusted address) only
Before=ssh.service sshd.service fwknop-server.service fwknopd.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$HELPER start
ExecStop=$HELPER stop

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable "$UNIT" >/dev/null 2>&1

# Knock only: the client needs the keys before the login test below.
if [[ -z $HOME_IP ]]; then
    echo
    echo "  Knock only: set up your fwknop client with these settings now (the login test below needs it)."
    show_text "$KEY" "$HMAC"
    ans=""
    read -r -p "  Also as a QR code? (installs qrencode) [y/N]: " ans || true
    if [[ $ans == [yY]* ]]; then show_qr "$KEY" "$HMAC"; fi
fi

# The safety net: a timer that removes the rule again unless it is cancelled below.
stop_rollback
systemd-run --quiet --unit="$ROLLBACK" --on-active="$ROLLBACK_SECS" \
    "$(command -v systemctl)" disable --now "$UNIT.service"

if ! systemctl restart "$UNIT"; then
    systemctl stop "$ROLLBACK.timer" >/dev/null 2>&1 || true
    systemctl disable --now "$UNIT" >/dev/null 2>&1 || true
    die "Couldn't add the SSH rule, so SSH is as before. fwknopd is set up."
fi
"$HELPER" status | sed 's/^/    /'

cat <<EOF

  The SSH rule is on. Sessions already open, like this one, keep working.
EOF
if [[ -n $HOME_IP ]]; then
    echo "  Now open a NEW terminal on a computer at $HOME_IP and SSH to this server as usual."
else
    knock_hint
fi
cat <<EOF
    - It logs in: come back here and type yes.
    - It doesn't, or there's no answer within $((ROLLBACK_SECS / 60)) minutes: the rule removes itself.
EOF
ans=""
read -r -t $((ROLLBACK_SECS - 15)) -p "  Did the new login work? [type yes]: " ans || true
if [[ $ans != yes ]]; then
    systemctl stop "$ROLLBACK.timer" >/dev/null 2>&1 || true
    systemctl disable --now "$UNIT" >/dev/null 2>&1 || true
    die "Removed the SSH rule again; SSH is as before. fwknopd stays set up. Check the trusted address or the client's fwknop settings (--show-text) and run this again."
fi
systemctl stop "$ROLLBACK.timer" >/dev/null 2>&1 || true
ok "Keeping the SSH rule (it is restored after every reboot)"

# ---------------------------------------------------------------------------------------------
say "Done"
cat <<EOF
  SSH port $SSH_PORT   open to: sessions already open, ${TRUSTED_TXT}and addresses that knock
  fwknopd        $SVC, UDP $SPA_PORT on $IFACE; a knock opens SSH for 30 seconds
  Other ports    unchanged

  Client settings   sudo bash $0 --show-text   (or --show-qr)
  Watch knocks      journalctl -u $SVC -f
  Knock only        sudo bash $0 --clear-ip    (removes a trusted address)
  Trust an address  edit $DEFAULTS, then: systemctl restart $UNIT
  Remove SSH rule   systemctl disable --now $UNIT
EOF

if [[ -n $HOME_IP ]]; then
    ans=""
    read -r -p "  Show the fwknop client settings? [t = text, q = QR code (installs qrencode), Enter = no]: " ans || true
    case $ans in
        [tT]*) show_text "$KEY" "$HMAC" ;;
        [qQyY]*) show_qr "$KEY" "$HMAC" ;;
    esac
fi
