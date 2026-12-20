#!/usr/bin/env bash
# E2E assertions — runs INSIDE the container, after setup.sh.
# systemd is PID 1: the daemons and Apache httpd (which serves Thruk)
# are managed through their units.
#
# Validates the whole stack end to end:
#   1. the 6 shinken daemons + httpd are active AND enabled via systemctl
#   2. a systemctl stop/start cycle works (validates the shipped units)
#   3. livestatus answers LQL on 50000 (hosts, services, Filter, Stats)
#   4. force check via COMMAND (arbiter log + last_check change)
#   4bis. check_ping works as the nagios user (ping_group_range sysctl)
#   5. Thruk answers HTTP on :80 under /thruk (via Apache) and shows the
#      monitoring data
#   6. no log flood (10s growth check)
#   7. no errors/tracebacks in the logs since startup
#
# Exit code: 0 if every test passed, 1 otherwise. Every test prints
# PASS/FAIL so a failure is identifiable in the CI log.
set -uo pipefail

E2E_DIR=/opt/e2e
PY=/usr/lib/shinken/venv/bin/python
LQL="$PY $E2E_DIR/lql.py"
START_TS=$(cat /run/shinken/e2e-start-ts 2>/dev/null || echo 0)
UNITS="shinken-arbiter shinken-scheduler shinken-poller shinken-broker shinken-receiver shinken-reactionner httpd"

PASS=0
FAIL=0
ok() { echo "PASS: $*"; PASS=$((PASS + 1)); }
ko() { echo "FAIL: $*"; FAIL=$((FAIL + 1)); }

# lql <query> : send a raw LQL query (\n escapes allowed) and print the response.
lql() { printf '%b' "$1" | $LQL; }

echo "=== E2E test run (start ts: $START_TS) ==="

# ------------------------------------------- 1. daemons via systemd
echo "--- 1. daemons via systemctl ---"
systemctl is-system-running | grep -q running \
    && ok "systemd is running (PID 1)" || ko "systemd not running"
for u in $UNITS; do
    state=$(systemctl is-active "$u" 2>/dev/null)
    [ "$state" = "active" ] && ok "$u is-active" || ko "$u is-active (got: $state)"
    enabled=$(systemctl is-enabled "$u" 2>/dev/null)
    [ "$enabled" = "enabled" ] && ok "$u is-enabled" || ko "$u is-enabled (got: $enabled)"
done

# ------------------------------------- 2. systemctl stop/start cycle (units)
echo "--- 2. systemctl stop/start cycle (validates the shipped units) ---"
systemctl stop shinken-reactionner
sleep 2
state=$(systemctl is-active shinken-reactionner 2>/dev/null)
[ "$state" = "inactive" ] && ok "systemctl stop shinken-reactionner -> inactive" \
    || ko "stop cycle: shinken-reactionner still $state"
systemctl start shinken-reactionner
sleep 3
state=$(systemctl is-active shinken-reactionner 2>/dev/null)
[ "$state" = "active" ] && ok "systemctl start shinken-reactionner -> active" \
    || ko "start cycle: shinken-reactionner is $state"
# httpd (serves Thruk) must also survive a systemctl restart.
systemctl restart httpd
sleep 3
state=$(systemctl is-active httpd 2>/dev/null)
[ "$state" = "active" ] && ok "systemctl restart httpd -> active" \
    || ko "restart cycle: httpd is $state"

# ---------------------------------------------------------------- 3. livestatus LQL
echo "--- 3. livestatus LQL ---"
hosts=$(lql 'GET hosts\nColumns: name\n\n')
echo "$hosts" | grep -q '^localhost$' && ok "GET hosts lists localhost" || ko "GET hosts missing localhost: $hosts"
echo "$hosts" | grep -q '^e2e-host$' && ok "GET hosts lists e2e-host" || ko "GET hosts missing e2e-host: $hosts"

services=$(lql 'GET services\nColumns: host_name description\n\n')
[ -n "$(echo "$services" | tr -d '[:space:]')" ] && ok "GET services is not empty" || ko "GET services is empty"
echo "$services" | grep -q 'e2e-host;e2e-load' && ok "GET services lists e2e-host;e2e-load" || ko "GET services missing e2e-host;e2e-load: $services"
echo "$services" | grep -q 'localhost;e2e-users' && ok "GET services lists localhost;e2e-users" || ko "GET services missing localhost;e2e-users: $services"

filtered=$(lql 'GET hosts\nColumns: name\nFilter: name = localhost\n\n')
[ "$filtered" = "localhost" ] && ok "Filter: name = localhost returns exactly localhost" \
    || ko "Filter returned: $(echo "$filtered" | tr '\n' '|')"

stats=$(lql 'GET hosts\nStats: state = 0\n\n')
echo "$stats" | grep -qE '^[0-9]+$' && ok "Stats: state = 0 returns a count ($stats)" \
    || ko "Stats returned: $stats"

# ---------------------------------------------------------------- 4. force check
echo "--- 4. force check via COMMAND ---"
before=$(lql 'GET hosts\nColumns: last_check\nFilter: name = e2e-host\n\n' | tr -d '[:space:]')
ts=$(date +%s)
lql "COMMAND [$ts] SCHEDULE_HOST_CHECK;e2e-host;$ts\n\n" > /dev/null
sleep 8
after=$(lql 'GET hosts\nColumns: last_check\nFilter: name = e2e-host\n\n' | tr -d '[:space:]')
if [ -n "$before" ] && [ -n "$after" ] && [ "$after" -gt "$before" ] 2>/dev/null; then
    ok "force check: last_check $before -> $after"
else
    ko "force check: last_check $before -> $after (command sent @$ts)"
fi
if awk -v ts="$START_TS" '/^\[/{ t=substr($0,2,10)+0 } t>=ts && /EXTERNAL COMMAND/ {found=1} END{exit !found}' \
        /var/log/shinken/arbiterd.log; then
    ok "arbiter log shows EXTERNAL COMMAND since startup"
else
    ko "arbiter log has no EXTERNAL COMMAND since startup"
fi

# Negative assertion: a COMMAND declaring an AuthUser without command
# rights (auditor: can_submit_commands=0, see conf/contacts/) must be
# REFUSED by the arbiter (enforce_command_authorization=1) -- the
# default_command_author fallback must NOT override an explicit AuthUser.
echo "--- 4ter. COMMAND with unauthorized AuthUser is refused ---"
ts=$(date +%s)
lql "COMMAND [$ts] SCHEDULE_HOST_CHECK;e2e-host;$ts\nAuthUser: auditor\n\n" > /dev/null
sleep 4
if awk -v ts="$ts" '/^\[/{ t=substr($0,2,10)+0 } t>=ts && /REFUSED/ && /auditor/ {found=1} END{exit !found}' \
        /var/log/shinken/arbiterd.log; then
    ok "COMMAND with AuthUser auditor (no rights) refused by the arbiter"
else
    ko "COMMAND with AuthUser auditor was NOT refused by the arbiter"
fi

# ------------------------------------------------- 4bis. check_ping (ping_group_range)
# The poller runs as the nagios user. In a rootless podman container the
# netns gets an empty ping_group_range (0 0), so unprivileged ICMP sockets
# are denied and check_ping fails with "CRITICAL - Could not interpret
# output from ping command". run-e2e.sh widens the sysctl at podman run;
# these assertions prove the fix end to end.
echo "--- 4bis. check_ping (user nagios, ping_group_range) ---"
CHECK_PING=/usr/lib64/nagios/plugins/check_ping
direct=$(su -s /bin/bash nagios -c "$CHECK_PING -H 127.0.0.1 -w 100,20% -c 200,60%" 2>&1)
direct_rc=$?
if [ $direct_rc -eq 0 ] && echo "$direct" | grep -q "PING OK"; then
    ok "check_ping executed as nagios returns PING OK"
else
    ko "check_ping as nagios failed (rc=$direct_rc): $direct"
fi
# Through the whole shinken chain: force a check of the e2e-ping service
# and read its plugin_output back from livestatus.
ts=$(date +%s)
lql "COMMAND [$ts] SCHEDULE_SVC_CHECK;localhost;e2e-ping;$ts\n\n" > /dev/null
ping_out=""
for i in $(seq 1 10); do
    sleep 3
    ping_out=$(lql 'GET services\nColumns: plugin_output\nFilter: host_name = localhost\nFilter: description = e2e-ping\n\n' | tr -d '[:space:]')
    case "$ping_out" in
        *PINGOK*) break;;
    esac
done
case "$ping_out" in
    *PINGOK*) ok "service e2e-ping checked by the poller returns PING OK";;
    *) ko "service e2e-ping did not return PING OK (last plugin_output: $ping_out)";;
esac

# ------------------------------------------------- 5. thruk via apache httpd
echo "--- 5. thruk via apache httpd (http://127.0.0.1/thruk/) ---"
state=$(systemctl is-active httpd 2>/dev/null)
[ "$state" = "active" ] && ok "httpd.service is-active (sert thruk)" || ko "httpd.service is $state"
# Apache basic auth (shipped thruk.conf: Require valid-user, htpasswd).
# Credentials set by setup.sh: thrukadmin:thrukadmin.
THRUK_AUTH="-u thrukadmin:thrukadmin"
code=$(curl -sL $THRUK_AUTH -o /tmp/thruk-root.html -w '%{http_code}' --max-time 30 http://127.0.0.1/thruk/ || echo 000)
if [ "$code" = "200" ]; then
    ok "thruk answers HTTP under /thruk/ via apache (code $code)"
else
    ko "thruk does not answer under /thruk/ (code $code)"
fi
if grep -qi 'thruk' /tmp/thruk-root.html 2>/dev/null; then
    ok "thruk page carries the Thruk UI"
else
    ko "thruk page has no Thruk marker"
fi
# Monitoring data through thruk: the status pages render their tables via
# javascript, so assert on the report endpoint /thruk/r/csv/<table> which
# returns the livestatus data server-side (CSV). This validates the whole
# chain apache -> thruk -> livestatus -> shinken.
thruk_hosts=$(curl -sL $THRUK_AUTH --max-time 30 "http://127.0.0.1/thruk/r/csv/hosts" 2>/dev/null)
if echo "$thruk_hosts" | grep -q 'e2e-host' && echo "$thruk_hosts" | grep -q 'localhost'; then
    ok "thruk renders host data (/thruk/r/csv/hosts lists e2e-host + localhost)"
else
    ko "thruk does not render host data (backend auth/config?) — see README 'Thruk' section"
fi
thruk_services=$(curl -sL $THRUK_AUTH --max-time 30 "http://127.0.0.1/thruk/r/csv/services" 2>/dev/null)
if echo "$thruk_services" | grep -q 'e2e-dummy' && echo "$thruk_services" | grep -q 'e2e-load'; then
    ok "thruk renders service data (/thruk/r/csv/services lists e2e services)"
else
    ko "thruk does not render service data"
fi

# ---------------------------------------------------------------- 6. log flood
echo "--- 6. log flood ---"
a1=$(wc -l < /var/log/shinken/arbiterd.log); b1=$(wc -l < /var/log/shinken/brokerd.log)
sleep 10
a2=$(wc -l < /var/log/shinken/arbiterd.log); b2=$(wc -l < /var/log/shinken/brokerd.log)
da=$((a2 - a1)); db=$((b2 - b1))
if [ "$da" -lt 50 ] && [ "$db" -lt 50 ]; then
    ok "no log flood (arbiter +$da lines/10s, broker +$db lines/10s)"
else
    ko "log flood suspected (arbiter +$da, broker +$db lines/10s)"
fi

# ---------------------------------------------------------------- 7. errors since startup
echo "--- 7. errors since startup ---"
# Timestamp-aware scan: track the current log timestamp (continuation
# lines of a traceback inherit it) and count ERROR/Traceback lines
# emitted since the daemons started.
errs=$(grep -hE "^\[[0-9]{10}\] ERROR:|Traceback" /var/log/shinken/*.log 2>/dev/null | awk -v ts="$START_TS" '
    { line=$0; if (match(line, /^\[[0-9]+\]/)) { t=substr(line, 2, 10)+0 } else { t=prev }
      if (t >= ts) c++
      prev=t }
    END { print c+0 }')
if [ "$errs" = "0" ]; then
    ok "no ERROR/Traceback in the shinken logs since startup"
else
    ko "$errs ERROR/Traceback line(s) since startup:"
    grep -hE "^\[[0-9]{10}\] ERROR:|Traceback" /var/log/shinken/*.log 2>/dev/null | tail -5
fi

# ---------------------------------------------------------------- summary
echo "=== E2E summary: $PASS passed, $FAIL failed ==="
[ "$FAIL" -eq 0 ]
